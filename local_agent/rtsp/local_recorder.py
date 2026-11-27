import os
import subprocess
import threading
import platform
from typing import Dict, List
import re
from local_agent.models.data_models import CameraInfo
from local_agent.logging.logger import setup_logger
from local_agent.utils.binary_utils import get_ffmpeg_path

logger = setup_logger("local_recorder")

class LocalRecorderService:
    def __init__(self, recordings_dir: str = "recordings"):
        self.recordings_dir = os.path.abspath(recordings_dir)
        self.active_processes: Dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()
        
        # Ensure base recordings directory exists
        os.makedirs(self.recordings_dir, exist_ok=True)

    def sanitize_filename(self, name: str) -> str:
        """Sanitizes camera name to be folder-safe."""
        return re.sub(r'[^a-zA-Z0-9_\-\.]', '_', name)

    def start_recording(self, cams, camera_locations = None):
        """Starts local segment recording for each discovered camera."""
        if isinstance(cams, CameraInfo):
            cams = [cams]
        if isinstance(camera_locations, dict) and "_id" in camera_locations:
            camera_locations = {cams[0].mac_address.replace(":", "").lower(): camera_locations}
        elif isinstance(camera_locations, str):
            camera_locations = {cams[0].mac_address.replace(":", "").lower(): {"_id": camera_locations, "location_name": camera_locations}}
        elif isinstance(camera_locations, dict):
            new_locs = {}
            for k, v in camera_locations.items():
                if isinstance(v, str):
                    new_locs[k] = {"_id": v, "location_name": v}
                elif isinstance(v, dict):
                    new_locs[k] = v
            camera_locations = new_locs
        elif camera_locations is None:
            camera_locations = {}

        with self.lock:
            for cam in cams:
                mac_clean = cam.mac_address.replace(":", "").lower()
                if mac_clean in self.active_processes and self.active_processes[mac_clean].poll() is None:
                    continue # Already recording

                if not cam.rtsp_url:
                    logger.warning(f"No RTSP URL for camera {cam.mac_address}, skipping local recording.")
                    continue

                # Resolve camera info from MongoDB
                info = camera_locations.get(mac_clean, {})
                db_id = info.get("camera_code") or info.get("_id") or mac_clean
                default_name = getattr(cam, "hostname", None) or getattr(cam, "model", None) or getattr(cam, "name", None) or f"camera_{mac_clean}"
                location_name = info.get("location_name") or default_name

                # Folder name should be the camera code as registered in the mongo db database
                folder_name = self.sanitize_filename(str(db_id))
                cam_dir = os.path.join(self.recordings_dir, folder_name)
                os.makedirs(cam_dir, exist_ok=True)
                
                # Video name must be location_name_time (location name of that camera saved in the db)
                video_prefix = self.sanitize_filename(str(location_name))
                file_pattern = f"{video_prefix}_%Y-%m-%d_%H-%M-%S.mp4"
                output_path = os.path.join(cam_dir, file_pattern)

                # FFmpeg segment command
                # -segment_time 900 = 15 minutes (900 seconds)
                # -strftime 1 enables datetime formatting in the output filename
                # movflags=frag_keyframe+empty_moov ensures files are playable immediately without waiting for file closure
                ffmpeg_exe = get_ffmpeg_path()
                cmd = [
                    ffmpeg_exe,
                    "-rtsp_transport", "tcp",
                    "-use_wallclock_as_timestamps", "1",
                    "-fflags", "+genpts+igndts+nobuffer",
                    "-i", cam.rtsp_url,
                    "-map", "0:v:0",
                    "-c:v", "copy",
                    "-f", "segment",
                    "-segment_time", "900",
                    "-segment_format", "mp4",
                    "-segment_format_options", "movflags=frag_keyframe+empty_moov+default_base_moof",
                    "-avoid_negative_ts", "make_zero",
                    "-strftime", "1",
                    "-reset_timestamps", "1",
                    output_path
                ]
                
                logger.info(f"Starting local recording for {cam.mac_address} at {cam_dir}")
                try:
                    # We can log the stderr to a specific log file for debugging
                    log_file = open(os.path.join(self.recordings_dir, f"record_{mac_clean}.log"), "w")
                    flags = subprocess.CREATE_NO_WINDOW if platform.system().lower() == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0
                    process = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log_file, creationflags=flags)
                    self.active_processes[mac_clean] = process
                except FileNotFoundError:
                    logger.error("FFmpeg not found! Please ensure FFmpeg is installed and added to your system PATH.")
                except Exception as e:
                    logger.error(f"Failed to start local FFmpeg recording for {cam.mac_address}: {e}")

    def stop_recording(self, cams):
        """Stops the local recording processes for the given cameras."""
        if isinstance(cams, CameraInfo):
            cams = [cams]
        with self.lock:
            for cam in cams:
                mac_clean = cam.mac_address.replace(":", "").lower()
                if mac_clean in self.active_processes:
                    logger.info(f"Stopping local recording for {cam.mac_address}")
                    process = self.active_processes[mac_clean]
                    try:
                        if process.stdin:
                            process.stdin.write(b"q\n")
                            process.stdin.flush()
                        process.wait(timeout=5)
                    except Exception:
                        try:
                            process.terminate()
                            process.wait(timeout=3)
                        except Exception:
                            try:
                                process.kill()
                            except Exception:
                                pass
                    del self.active_processes[mac_clean]

    def stop_all(self):
        """Stops all active FFmpeg recording processes immediately."""
        with self.lock:
            for mac, process in list(self.active_processes.items()):
                logger.info(f"Stopping local recording process for {mac}")
                try:
                    if process.stdin:
                        process.stdin.write(b"q\n")
                        process.stdin.flush()
                    process.wait(timeout=2)
                except Exception:
                    try:
                        process.terminate()
                        process.wait(timeout=2)
                    except Exception:
                        try:
                            process.kill()
                        except Exception:
                            pass
            self.active_processes.clear()

    def check_health(self) -> List[str]:
        """Checks if any FFmpeg recording processes crashed and returns their MACs."""
        dead_streams = []
        with self.lock:
            for mac, process in self.active_processes.items():
                if process.poll() is not None:
                    logger.warning(f"Local recording FFmpeg process for stream {mac} died unexpectedly.")
                    dead_streams.append(mac)
            
            for mac in dead_streams:
                del self.active_processes[mac]
        return dead_streams
