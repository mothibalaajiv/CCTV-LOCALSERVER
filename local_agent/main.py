import time
import threading
import datetime
from typing import List
import sys
import os
import atexit
import signal
import ctypes
import platform
import subprocess

# Ensure the parent directory is in the Python path so 'local_agent' can be resolved
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from local_agent.config.settings import settings
from local_agent.logging.logger import setup_logger

from local_agent.discovery.network_scanner import NetworkScanner
from local_agent.discovery.change_detector import CameraChangeDetector
from local_agent.metadata.local_server_info import LocalServerMetadataService
from local_agent.metadata.camera_metadata import CameraMetadataAggregator
from local_agent.metadata.local_server_info import LocalServerInfo
from local_agent.rtsp.rtsp_validator import RTSPValidator
from local_agent.rtsp.stream_verifier import StreamVerifier
from local_agent.rtsp.stream_pusher import StreamPusherService
from local_agent.rtsp.local_recorder import LocalRecorderService
from local_agent.db.mongo_client import MongoService
from local_agent.cloud.api_client import CloudAPIClient
from local_agent.cloud.communication import CloudCommunicationService

from local_agent.heartbeat.heartbeat_service import HeartbeatService
from local_agent.monitoring.health_checker import HealthChecker
from local_agent.monitoring.transmission_verifier import TransmissionVerifier
from local_agent.monitoring.diagnostics_service import DiagnosticsService
from local_agent.recovery.cloud_recovery import CloudRecoveryService
from local_agent.models.data_models import CloudMetadataPayload

logger = setup_logger("main")

class LocalServerAgent:
    def __init__(self):
        self.api_client = CloudAPIClient()
        self.cloud_service = CloudCommunicationService(self.api_client)
        
        # Local state
        self.local_server_info = LocalServerMetadataService.get_server_info()
        self.network_scanner = NetworkScanner(settings.LOCAL_SUBNET)
        self.change_detector = CameraChangeDetector()
        self.camera_aggregator = CameraMetadataAggregator()
        self.stream_pusher = StreamPusherService()
        self.local_recorder = LocalRecorderService()
        self.rtsp_validator = RTSPValidator()
        self.mongo_service = MongoService()
        self.stream_verifier = StreamVerifier(self.api_client)
        
        self.heartbeat_service = HeartbeatService(self.api_client, self.local_server_info.mac_address)
        self.health_checker = HealthChecker(self.api_client)
        self.transmission_verifier = TransmissionVerifier(self.api_client)
        self.recovery_service = CloudRecoveryService(self.api_client)
        self.diagnostics_service = DiagnosticsService(self.api_client, self.local_server_info)
        
        # Thread control
        self.running = False
        self.current_cameras = []
        self._stopped = False
        self._auth_lock = threading.Lock()
        self._authorized = False
        self._auth_info = {}
        self._last_auth_check = 0.0
        self.status_callback = None
        self._kill_zombie_ffmpeg()
        self._register_exit_handlers()

    def _kill_zombie_ffmpeg(self):
        try:
            if platform.system().lower() == "windows":
                subprocess.run(["taskkill", "/f", "/im", "ffmpeg.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            pass
        
    def _register_exit_handlers(self):
        atexit.register(self.stop)
        
        def _sig_handler(signum, frame):
            logger.info(f"Received exit signal ({signum}), stopping agent...")
            self.stop()
            sys.exit(0)
            
        try:
            signal.signal(signal.SIGINT, _sig_handler)
            signal.signal(signal.SIGTERM, _sig_handler)
            if hasattr(signal, "SIGBREAK"):
                signal.signal(signal.SIGBREAK, _sig_handler)
        except Exception:
            pass
            
        if platform.system().lower() == "windows":
            try:
                @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_uint)
                def _console_ctrl_handler(event):
                    # 0: CTRL_C_EVENT, 1: CTRL_BREAK_EVENT, 2: CTRL_CLOSE_EVENT, 5: CTRL_LOGOFF_EVENT, 6: CTRL_SHUTDOWN_EVENT
                    logger.info(f"Windows console exit event ({event}) detected, stopping agent...")
                    self.stop()
                    return True
                self._console_ctrl_handler = _console_ctrl_handler
                ctypes.windll.kernel32.SetConsoleCtrlHandler(self._console_ctrl_handler, True)
            except Exception as e:
                logger.warning(f"Could not register Windows Console Ctrl Handler: {e}")

    def stop(self):
        """Stops all active recordings, stream pushing, and background threads cleanly."""
        if self._stopped:
            return
        self._stopped = True
        logger.info("Stopping Local Server Agent and terminating all stream & recording processes...")
        self.running = False
        
        try:
            self.stream_pusher.stop_all()
        except Exception as e:
            logger.error(f"Error stopping stream pushers: {e}")
            
        try:
            self.local_recorder.stop_all()
        except Exception as e:
            logger.error(f"Error stopping local recorders: {e}")
            
        try:
            if platform.system().lower() == "windows":
                subprocess.run(["taskkill", "/f", "/t", "/im", "ffmpeg.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            pass
            
        try:
            self.mongo_service.set_all_streams_offline()
        except Exception:
            pass
            
        try:
            if self._authorized and self.local_server_info.mac_address:
                self.heartbeat_service.send_heartbeat(0, agent_status="offline")
        except Exception:
            pass
        logger.info("Local Server Agent stopped cleanly.")

    def start(self):
        """Starts background threads for the agent."""
        logger.info("Starting Local Server Agent...")
        self._register_exit_handlers()
        try:
            if platform.system().lower() == "windows":
                subprocess.run(["taskkill", "/f", "/t", "/im", "ffmpeg.exe"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        except Exception:
            pass
        self.running = True
        
        # Start Discovery thread
        discovery_thread = threading.Thread(target=self._discovery_loop, daemon=True)
        discovery_thread.start()
        
        # Start Heartbeat thread
        heartbeat_thread = threading.Thread(target=self._heartbeat_loop, daemon=True)
        heartbeat_thread.start()
        
        # Start Health Monitor thread
        health_thread = threading.Thread(target=self._health_loop, daemon=True)
        health_thread.start()

        try:
            while self.running:
                time.sleep(1)
        except (KeyboardInterrupt, SystemExit):
            logger.info("KeyboardInterrupt/SystemExit detected, stopping Local Server Agent...")
        finally:
            self.stop()
            
    def _notify_status(self, authorized: bool, text: str):
        if callable(self.status_callback):
            try:
                self.status_callback(authorized, text)
            except Exception:
                pass

    def _halt_all_operations(self, reason: str):
        try:
            self.stream_pusher.stop_all()
        except Exception as e:
            logger.error(f"Error halting stream pushers: {e}")
        try:
            self.local_recorder.stop_all()
        except Exception as e:
            logger.error(f"Error halting local recorders: {e}")
        self.current_cameras = []
        try:
            self.camera_aggregator.cached_cameras.clear()
            self.change_detector.known_cameras.clear()
            self.change_detector.missed_counts.clear()
        except Exception:
            pass
        try:
            if self.mongo_service and getattr(self.mongo_service, "_last_authorized_site_id", None):
                self.mongo_service.set_all_streams_offline()
                self.mongo_service._last_authorized_site_id = None
        except Exception as e:
            logger.error(f"Error setting offline status while halting: {e}")
        self._notify_status(False, f"Blocked — {reason}")

    def _refresh_authorization(self, force: bool = False) -> bool:
        with self._auth_lock:
            now = time.time()
            if not force and self._last_auth_check > 0 and (now - self._last_auth_check) < 15.0:
                return self._authorized

            self._last_auth_check = now

            # Dynamically detect the currently connected Edge Hub (gateway router) MAC & IP
            latest_info = LocalServerMetadataService.get_server_info()
            prev_mac = self.local_server_info.mac_address
            self.local_server_info.mac_address = latest_info.mac_address
            self.local_server_info.ip_address = latest_info.ip_address
            self.local_server_info.timestamp = latest_info.timestamp
            self.heartbeat_service.mac_address = latest_info.mac_address

            was_authorized = self._authorized
            if prev_mac and latest_info.mac_address != prev_mac:
                logger.warning(f"Connected Edge Hub changed: {prev_mac} -> {latest_info.mac_address or 'none'}")
                self._logged_block_once = False
                if was_authorized:
                    self._authorized = False
                    self._halt_all_operations("Connected Edge Hub changed")
                    was_authorized = False

            if not latest_info.mac_address:
                self._authorized = False
                reason = "No Edge Hub router detected on local network"
                self._auth_info = {"authorized": False, "reason": reason}
                if was_authorized or force or not getattr(self, "_logged_block_once", False):
                    logger.warning(f"Edge Hub blocked: {reason}")
                    self._logged_block_once = True
                self._halt_all_operations(reason)
                return False

            auth = self.mongo_service.get_server_auth_status(latest_info.mac_address)
            self._auth_info = auth

            if auth.get("authorized"):
                self._authorized = True
                self._logged_block_once = False
                if not was_authorized:
                    logger.info(
                        f"Edge Hub authorized ({latest_info.mac_address}): Server #{auth.get('server_id')} -> Site #{auth.get('site_id')} ({auth.get('site_name')})"
                    )
                    self.mongo_service._preload_cache()
                self._notify_status(
                    True,
                    f"Running (Site #{auth.get('site_id')} - {auth.get('site_name') or 'Active'} | Hub {latest_info.mac_address})",
                )
                return True

            self._authorized = False
            reason = auth.get("reason", "Unauthorized Edge Hub")
            if was_authorized or force or not getattr(self, "_logged_block_once", False):
                logger.warning(f"Edge Hub blocked ({latest_info.mac_address}): {reason}")
                self._logged_block_once = True
            self._halt_all_operations(reason)
            return False

    def _discovery_loop(self):
        while self.running:
            try:
                if not self._refresh_authorization():
                    time.sleep(15)
                    continue

                # 1. Discover IPs
                active_ips = self.network_scanner.scan()
                
                # 2. Collect Metadata
                new_camera_list = []
                import socket
                for ip in active_ips:
                    # If this camera is already cached and validated, reuse it directly to avoid overloading camera with RTSP probes
                    if ip in self.camera_aggregator.cached_cameras:
                        cached_cam = self.camera_aggregator.cached_cameras[ip]
                        if cached_cam.rtsp_url and cached_cam.validation_status:
                            if not cached_cam.registered_mac:
                                db_info = self.mongo_service.get_camera_db_info(cached_cam.mac_address, cached_cam.ip_address)
                                if db_info:
                                    reg_mac = db_info.get("registered_mac")
                                    if reg_mac and cached_cam.mac_address.lower() != reg_mac.lower():
                                        cached_cam.observed_mac = cached_cam.mac_address
                                        cached_cam.mac_address = reg_mac
                                    cached_cam.registered_mac = reg_mac
                                    cached_cam.camera_code = db_info.get("camera_code")
                                    cached_cam.location_name = db_info.get("location_name")
                            new_camera_list.append(cached_cam)
                            continue

                    try:
                        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                            s.settimeout(1.0)
                            if s.connect_ex((ip, 554)) != 0:
                                continue
                    except Exception:
                        continue
                        
                    cam_info = self.camera_aggregator.create_camera_info(ip)
                    
                    # Check if it's actually a camera by strictly validating its RTSP URL or ONVIF
                    is_valid_camera = False
                    
                    if cam_info.rtsp_url:
                        cam_info.validation_status = self.rtsp_validator.validate_url(cam_info.rtsp_url)
                        if cam_info.validation_status:
                            is_valid_camera = True
                            
                    if not is_valid_camera and cam_info.onvif_info:
                        # Sometimes RTSP validation fails but ONVIF succeeded. We still count it as a camera.
                        cam_info.validation_status = True
                        is_valid_camera = True

                    if is_valid_camera:
                        # Associate discovered device with permanent registered camera in DB
                        db_info = self.mongo_service.get_camera_db_info(cam_info.mac_address, cam_info.ip_address)
                        if db_info:
                            registered_mac = db_info.get("registered_mac")
                            if registered_mac and cam_info.mac_address.lower() != registered_mac.lower():
                                logger.info(
                                    f"Associating discovered device MAC {cam_info.mac_address} with existing registered camera "
                                    f"(Code: {db_info['camera_code']}, Reg MAC: {registered_mac}, Location: {db_info['location_name']}) "
                                    f"matched via {db_info.get('matched_via', 'fallback')}."
                                )
                                cam_info.observed_mac = cam_info.mac_address
                                cam_info.mac_address = registered_mac
                            cam_info.registered_mac = registered_mac
                            cam_info.camera_code = db_info.get("camera_code")
                            cam_info.location_name = db_info.get("location_name")
                        self.camera_aggregator.cached_cameras[ip] = cam_info
                        new_camera_list.append(cam_info)
                    elif ip not in self.camera_aggregator.cached_cameras:
                        self.camera_aggregator.cached_cameras.pop(ip, None)
                    
                # 3. Detect Changes
                new_cams, removed_cams, changed_cams = self.change_detector.detect_changes(new_camera_list)
                
                # Update local state
                self.current_cameras = new_camera_list
                
                # 4. Transmit changes or full state
                if new_cams or removed_cams or changed_cams:
                    # Send full payload sync
                    payload = CloudMetadataPayload(
                        local_server_mac=self.local_server_info.mac_address,
                        local_server_info=self.local_server_info,
                        cameras=self.current_cameras,
                        timestamp=datetime.datetime.utcnow().isoformat() + "Z"
                    )
                    self.cloud_service.send_metadata(payload)
                    
                    # Manage stream pushing (On-demand mode: do not push on discovery)
                    if removed_cams:
                        if settings.CLOUD_SSH_HOST:
                            self.stream_pusher.stop_pushing(removed_cams)
                        self.local_recorder.stop_recording(removed_cams)
                        for cam in removed_cams:
                            self.mongo_service.update_camera_stream_status(cam.mac_address, "offline", cam.ip_address)
                        
                # Check health of ffmpeg processes (cloud streaming: restart only if still actively requested)
                dead_streams = self.stream_pusher.check_health()
                if dead_streams:
                    active_clean = [m.replace(":", "").lower().strip() for m in self.heartbeat_service.last_active_streams]
                    for d_mac in dead_streams:
                        self.mongo_service.update_camera_stream_status(d_mac, "offline")
                    all_known = {c.mac_address.replace(":", "").lower(): c for c in (list(self.current_cameras) + list(self.camera_aggregator.cached_cameras.values())) if c.mac_address}
                    restart_cams = [all_known[mac] for mac in dead_streams if mac in all_known and mac in active_clean]
                    if restart_cams:
                        logger.info(f"Restarting {len(restart_cams)} requested cloud streams...")
                        self.stream_pusher.start_pushing(restart_cams)
                        for cam in restart_cams:
                            self.mongo_service.update_camera_stream_status(cam.mac_address, "online", cam.ip_address)
                        
                # Check health of ffmpeg processes (local recording)
                dead_recordings = self.local_recorder.check_health()
                if dead_recordings:
                    logger.info(f"Attempting to restart {len(dead_recordings)} dead local recordings...")
                    all_known = {c.mac_address.replace(":", "").lower(): c for c in (list(self.current_cameras) + list(self.camera_aggregator.cached_cameras.values())) if c.mac_address}
                    restart_cams = [all_known[mac] for mac in dead_recordings if mac in all_known]
                    for cam in restart_cams:
                        db_info = self.mongo_service.get_camera_db_info(cam.mac_address, cam.ip_address)
                        if db_info:
                            site_id = self._auth_info.get("site_id")
                            if site_id:
                                self.mongo_service.bind_camera_to_site(db_info["camera_code"], site_id)
                            self.local_recorder.start_recording(cam, db_info)
                    
                if new_cams or removed_cams or changed_cams:
                    for cam in new_cams:
                        self.cloud_service.notify_camera_change("added", cam.model_dump())
                        
                        # Check MongoDB for location and start local recording
                        db_info = self.mongo_service.get_camera_db_info(cam.mac_address, cam.ip_address)
                        if db_info:
                            site_id = self._auth_info.get("site_id")
                            if site_id:
                                self.mongo_service.bind_camera_to_site(db_info["camera_code"], site_id)
                            logger.info(f"Camera {cam.mac_address} found in DB (Code: {db_info['camera_code']}, Location: {db_info['location_name']}). Starting local recording.")
                            self.local_recorder.start_recording(cam, db_info)
                        else:
                            logger.info(f"Camera {cam.mac_address} not found in DB. Skipping local recording.")

                    for cam in removed_cams:
                        self.cloud_service.notify_camera_change("removed", cam.model_dump())
                        
                    for cam in changed_cams:
                        self.cloud_service.notify_camera_change("updated", cam.model_dump())
                        
            except Exception as e:
                logger.error(f"Error in discovery loop: {e}")
                
            time.sleep(settings.DISCOVERY_INTERVAL)

    def _heartbeat_loop(self):
        while self.running:
            try:
                if not self._refresh_authorization():
                    time.sleep(settings.HEARTBEAT_INTERVAL)
                    continue

                active_streams = self.heartbeat_service.send_heartbeat(len(self.current_cameras))
                active_clean = [m.replace(":", "").lower().strip() for m in (active_streams or [])]

                # Manage on-demand RTSP streaming to cloud
                for cam in self.current_cameras:
                    if not cam.mac_address:
                        continue
                    cam_clean = cam.mac_address.replace(":", "").lower().strip()
                    if cam_clean in active_clean:
                        # Stream requested by website viewer: start if not already running
                        if cam_clean not in self.stream_pusher.active_processes or self.stream_pusher.active_processes[cam_clean].poll() is not None:
                            logger.info(f"On-demand viewer active for camera {cam.mac_address} ({cam.camera_code or 'cam'}). Starting cloud stream push...")
                            self.stream_pusher.start_pushing([cam])
                            self.mongo_service.update_camera_stream_status(cam.mac_address, "online", cam.ip_address)
                    else:
                        # No active viewer on website: terminate cloud push to conserve bandwidth & resources
                        if cam_clean in self.stream_pusher.active_processes and self.stream_pusher.active_processes[cam_clean].poll() is None:
                            logger.info(f"No active viewers for camera {cam.mac_address} ({cam.camera_code or 'cam'}). Stopping on-demand cloud stream push...")
                            self.stream_pusher.stop_pushing([cam])
                            self.mongo_service.update_camera_stream_status(cam.mac_address, "offline", cam.ip_address)

                # Touch local_servers heartbeat timestamp only while server remains active (never force is_active=True)
                if self.mongo_service and self.mongo_service.db is not None and self._auth_info.get("server_id"):
                    try:
                        sid = str(self._auth_info["server_id"])
                        sid_candidates = [sid, int(sid)] if sid.isdigit() else [sid]
                        self.mongo_service.db.get_collection("local_servers").update_one(
                            {"server_id": {"$in": sid_candidates}, "is_active": True},
                            {"$set": {"updated_at": datetime.datetime.utcnow()}}
                        )
                    except Exception:
                        pass
            except Exception as e:
                logger.error(f"Error in heartbeat loop: {e}")
            time.sleep(settings.HEARTBEAT_INTERVAL)

    def _health_loop(self):
        while self.running:
            try:
                if not self._refresh_authorization():
                    time.sleep(settings.HEALTH_CHECK_INTERVAL)
                    continue

                # Check Cloud Health
                health_status = self.health_checker.check_health()
                
                # Trigger Recovery if anything is down
                if not all([
                    health_status.api_status, 
                    health_status.metadata_status, 
                    health_status.stream_receiver_status, 
                    health_status.hls_status, 
                    health_status.database_status
                ]):
                    logger.warning("Cloud services degraded. Attempting recovery.")
                    self.recovery_service.attempt_recovery(health_status)
                    
                # Verify streams are being received
                for cam in self.current_cameras:
                    if cam.mac_address:
                        # Periodically verify
                        self.transmission_verifier.verify_metadata_received(cam.mac_address)
                        self.transmission_verifier.verify_stream_publishing(cam.mac_address)
                        
                # Collect and transmit troubleshooting & diagnostic report
                self.diagnostics_service.collect_and_send(
                    self.current_cameras,
                    self.stream_pusher,
                    self.local_recorder,
                    self.mongo_service
                )
                        
            except Exception as e:
                logger.error(f"Error in health loop: {e}")
                
            time.sleep(settings.HEALTH_CHECK_INTERVAL)

from local_agent.utils.single_instance import SingleInstance

if __name__ == "__main__":
    single_inst = SingleInstance("Global\\CCTV_Local_Agent_Singleton_Mutex")
    if not single_inst.acquire():
        logger.warning("Another instance of CCTV Local Server Agent is already running. Exiting.")
        sys.exit(0)
    try:
        agent = LocalServerAgent()
        agent.start()
    finally:
        single_inst.release()
