import subprocess
import threading
import platform
import time
import os
import sys
from typing import Dict, List
from local_agent.models.data_models import CameraInfo
from local_agent.config.settings import settings
from local_agent.logging.logger import setup_logger
from local_agent.utils.binary_utils import get_ffmpeg_path

logger = setup_logger("stream_pusher")

class StreamPusherService:
    def __init__(self):
        self.active_processes: Dict[str, subprocess.Popen] = {}
        self.restart_cooldowns: Dict[str, float] = {}
        self.lock = threading.Lock()
        
    def start_pushing(self, cameras):
        """Starts an FFmpeg process to push the RTSP stream for each new camera."""
        if isinstance(cameras, CameraInfo):
            cameras = [cameras]
        if not settings.CLOUD_SSH_HOST:
            logger.error("CLOUD_SSH_HOST not set, cannot push streams.")
            return

        with self.lock:
            for cam in cameras:
                mac_clean = cam.mac_address.replace(":", "").lower()
                if mac_clean in self.active_processes and self.active_processes[mac_clean].poll() is None:
                    continue # Already running

                if not cam.rtsp_url:
                    logger.warning(f"No RTSP URL for camera {cam.mac_address}, skipping push.")
                    continue

                ffmpeg_path = get_ffmpeg_path()
                cloud_port = getattr(settings, 'CLOUD_RTSP_PORT', 443) or 443
                cloud_url = f"rtsp://{settings.CLOUD_SSH_HOST}:{cloud_port}/{mac_clean}"
                
                cmd = [
                    ffmpeg_path,
                    "-hide_banner", "-loglevel", "warning",
                    "-use_wallclock_as_timestamps", "1",
                    "-fflags", "+genpts+igndts+nobuffer",
                    "-rtsp_transport", "tcp",
                    "-timeout", "5000000",
                    "-i", cam.rtsp_url,
                    "-map", "0:v:0",
                    "-c:v", "copy",
                    "-avoid_negative_ts", "make_zero",
                    "-max_muxing_queue_size", "1024",
                    "-f", "rtsp",
                    "-rtsp_transport", "tcp",
                    "-pkt_size", "1316",
                    cloud_url
                ]
                
                logger.info(f"Starting stream push for {cam.mac_address} to {cloud_url}")
                try:
                    # Open a log file for this specific stream to capture ffmpeg warnings/errors
                    if getattr(sys, 'frozen', False):
                        base_dir = os.path.dirname(sys.executable)
                    else:
                        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
                    log_path = os.path.join(base_dir, f"ffmpeg_{mac_clean}.log")
                    log_file = open(log_path, "w")
                    flags = subprocess.CREATE_NO_WINDOW if platform.system().lower() == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0
                    process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=log_file, creationflags=flags)
                    self.active_processes[mac_clean] = process
                except FileNotFoundError:
                    logger.error("FFmpeg not found! Please ensure FFmpeg is installed and added to your system PATH.")
                    break # Stop trying if ffmpeg is totally missing
                except Exception as e:
                    logger.error(f"Failed to start FFmpeg for {cam.mac_address}: {e}")

    def stop_pushing(self, cameras):
        """Stops the FFmpeg process for removed cameras."""
        if isinstance(cameras, CameraInfo):
            cameras = [cameras]
        with self.lock:
            for cam in cameras:
                mac_clean = cam.mac_address.replace(":", "").lower()
                process = self.active_processes.pop(mac_clean, None)
                if process:
                    logger.info(f"Stopping stream push for {cam.mac_address}")
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()

    def stop_all(self):
        """Stops all active FFmpeg stream pushing processes immediately."""
        with self.lock:
            for mac, process in list(self.active_processes.items()):
                logger.info(f"Stopping stream push process for {mac}")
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
        """Checks if any FFmpeg processes crashed and returns their MACs after cooldown."""
        dead_streams = []
        now = time.time()
        with self.lock:
            for mac, process in list(self.active_processes.items()):
                if process.poll() is not None:
                    last_restart = self.restart_cooldowns.get(mac, 0)
                    if now - last_restart >= 3.0:
                        logger.warning(f"FFmpeg process for stream {mac} died unexpectedly (code {process.returncode}).")
                        dead_streams.append(mac)
                        self.restart_cooldowns[mac] = now
                        del self.active_processes[mac]
        return dead_streams
