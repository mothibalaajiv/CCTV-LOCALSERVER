import datetime
import time
import socket
import psutil
import platform
from typing import List, Dict, Any, Optional
from local_agent.cloud.api_client import CloudAPIClient
from local_agent.models.data_models import (
    CameraInfo, LocalServerInfo, CameraDiagnosticInfo, ServerDiagnosticsPayload
)
from local_agent.logging.logger import setup_logger

logger = setup_logger("diagnostics_service")

class DiagnosticsService:
    def __init__(self, api_client: CloudAPIClient, local_server_info: LocalServerInfo):
        self.api_client = api_client
        self.local_server_info = local_server_info
        self.start_time = time.time()

    def _check_port(self, ip: str, port: int, timeout: float = 1.0) -> bool:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.settimeout(timeout)
                return s.connect_ex((ip, port)) == 0
        except Exception:
            return False

    def collect_and_send(
        self,
        current_cameras: List[CameraInfo],
        stream_pusher: Any,
        local_recorder: Any,
        mongo_service: Any
    ) -> bool:
        try:
            timestamp = datetime.datetime.utcnow().isoformat() + "Z"
            
            # 1. System stats
            cpu_usage = psutil.cpu_percent(interval=None)
            memory_info = psutil.virtual_memory()
            memory_usage = memory_info.percent
            
            disk_info = psutil.disk_usage("/") if platform.system() != "Windows" else psutil.disk_usage("C:\\")
            disk_free_gb = round(disk_info.free / (1024**3), 2)
            disk_total_gb = round(disk_info.total / (1024**3), 2)
            
            uptime_seconds = round(time.time() - self.start_time, 2)
            
            # Count ffmpeg processes
            ffmpeg_count = 0
            for proc in psutil.process_iter(["name"]):
                try:
                    if proc.info["name"] and "ffmpeg" in proc.info["name"].lower():
                        ffmpeg_count += 1
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    pass
            
            # 2. Camera Diagnostics
            cam_diagnostics: List[CameraDiagnosticInfo] = []
            for cam in current_cameras:
                mac_clean = cam.mac_address.replace(":", "").lower() if cam.mac_address else ""
                
                # Check cloud push status
                cloud_status = "stopped"
                if hasattr(stream_pusher, "active_processes") and mac_clean in stream_pusher.active_processes:
                    proc = stream_pusher.active_processes[mac_clean]
                    if proc and proc.poll() is None:
                        cloud_status = "active"
                    else:
                        cloud_status = "error"
                        
                # Check local recording status
                rec_status = "stopped"
                if hasattr(local_recorder, "active_processes") and mac_clean in local_recorder.active_processes:
                    proc = local_recorder.active_processes[mac_clean]
                    if proc and proc.poll() is None:
                        rec_status = "active"
                    else:
                        rec_status = "error"

                # Check ping/TCP reachability: if already actively streaming or recording, it is guaranteed reachable!
                if cloud_status == "active" or rec_status == "active":
                    ping_ok = True
                    rtsp_reachable = True
                else:
                    ping_ok = self._check_port(cam.ip_address, 554) or self._check_port(cam.ip_address, 80)
                    rtsp_reachable = bool(cam.rtsp_url and getattr(cam, "validation_status", False))
                        
                # Lookup camera in mongo if available
                cam_code = None
                location = None
                if mongo_service:
                    try:
                        db_info = mongo_service.get_camera_db_info(cam.mac_address, cam.ip_address)
                        if db_info:
                            cam_code = db_info.get("camera_code")
                            location = db_info.get("location_name")
                    except Exception:
                        pass
                        
                error_msg = None
                if not ping_ok:
                    error_msg = "Camera unreachable on network (ping failed)"
                elif cloud_status == "error":
                    error_msg = "Cloud stream pushing process terminated unexpectedly"
                elif rec_status == "error":
                    error_msg = "Local recording process terminated unexpectedly"
                elif not rtsp_reachable:
                    error_msg = "RTSP stream validation failed"

                current_footage = None
                if cam_code:
                    import os
                    cam_dir = os.path.join("recordings", str(cam_code))
                    if hasattr(local_recorder, "recordings_dir"):
                        cam_dir = os.path.join(local_recorder.recordings_dir, str(cam_code))
                        
                    if os.path.exists(cam_dir):
                        try:
                            files = [f for f in os.listdir(cam_dir) if f.endswith(".mp4")]
                            if files:
                                latest_file = max(files, key=lambda x: os.path.getmtime(os.path.join(cam_dir, x)))
                                current_footage = latest_file
                        except Exception:
                            pass

                cam_diagnostics.append(
                    CameraDiagnosticInfo(
                        camera_mac=cam.mac_address or "unknown",
                        camera_ip=cam.ip_address,
                        camera_code=cam_code,
                        location_name=location,
                        rtsp_url=cam.rtsp_url,
                        ping_status=ping_ok,
                        rtsp_reachable=rtsp_reachable,
                        recording_status=rec_status,
                        cloud_push_status=cloud_status,
                        error_message=error_msg,
                        current_footage_name=current_footage,
                        last_checked=timestamp
                    )
                )

            active_recs = sum(1 for c in cam_diagnostics if c.recording_status == "active")
            active_clouds = sum(1 for c in cam_diagnostics if c.cloud_push_status == "active")

            payload = ServerDiagnosticsPayload(
                local_server_mac=self.local_server_info.mac_address,
                local_server_ip=self.local_server_info.ip_address,
                hostname=self.local_server_info.hostname,
                cpu_usage_percent=cpu_usage,
                memory_usage_percent=memory_usage,
                disk_free_gb=disk_free_gb,
                disk_total_gb=disk_total_gb,
                uptime_seconds=uptime_seconds,
                active_recordings_count=active_recs,
                active_cloud_streams_count=active_clouds,
                ffmpeg_process_count=ffmpeg_count,
                agent_status="active" if cpu_usage < 90 and memory_usage < 90 else "degraded",
                cameras=cam_diagnostics,
                timestamp=timestamp
            )

            # Update MongoDB directly for instant website sync
            if mongo_service and getattr(mongo_service, "db", None) is not None:
                try:
                    payload_dict = payload.model_dump()
                    mongo_service.db.get_collection("diagnostics").update_one(
                        {"local_server_mac": self.local_server_info.mac_address},
                        {"$set": payload_dict},
                        upsert=True
                    )
                    mongo_service.db.get_collection("local_servers").update_many(
                        {"mac_address": self.local_server_info.mac_address},
                        {"$set": {"is_active": True, "updated_at": datetime.datetime.utcnow()}}
                    )
                except Exception as me:
                    logger.debug(f"Direct Mongo diagnostics update: {me}")

            logger.debug("Transmitting diagnostics to cloud...")
            response = self.api_client.post("/diagnostics", payload.model_dump())
            if response is not None:
                logger.debug("Diagnostics transmitted successfully.")
                return True
            return False

        except Exception as e:
            logger.error(f"Failed to collect/send diagnostics: {e}")
            return False
