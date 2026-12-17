import datetime
import subprocess
import re
import platform
from typing import Dict, Any, Optional
from local_agent.models.data_models import CameraInfo
from local_agent.discovery.onvif_discovery import ONVIFDiscoveryService
from local_agent.config.settings import settings
from local_agent.logging.logger import setup_logger
from local_agent.utils.binary_utils import get_ffmpeg_path

logger = setup_logger("camera_metadata")

def get_mac_from_arp(ip: str) -> str:
    """Attempts to resolve MAC address for a given IP using ARP table."""
    try:
        system = platform.system().lower()
        flags = subprocess.CREATE_NO_WINDOW if system == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        if system == "windows":
            res = subprocess.run(["arp", "-a", ip], capture_output=True, text=True, creationflags=flags)
            match = re.search(r"([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})", res.stdout)
            if match:
                return match.group(0).replace('-', ':').lower()
        else:
            res = subprocess.run(["arp", "-n", ip], capture_output=True, text=True)
            match = re.search(r"([0-9A-Fa-f]{2}[:-]){5}([0-9A-Fa-f]{2})", res.stdout)
            if match:
                return match.group(0).lower()
    except Exception as e:
        logger.debug(f"Failed to get MAC for {ip}: {e}")
    return ""

class CameraMetadataAggregator:
    def __init__(self):
        self.onvif_service = ONVIFDiscoveryService()
        self.cached_cameras: Dict[str, CameraInfo] = {}

    def _find_working_rtsp_url(self, ip: str, username: str, password: str) -> Optional[str]:
        """Tests common RTSP stream endpoints against the camera if ONVIF discovery fails."""
        candidate_paths = [
            "/video/live?channel=1&subtype=0&unicast=true&proto=Onvif", # CPPLUS / Dahua ONVIF
            "/cam/realmonitor?channel=1&subtype=0", # Dahua / Amcrest / Lorex
            "/Streaming/Channels/101", # Hikvision main
            "/stream1", # TP-Link / Tapo / Vigi / Uniview
            "/live/ch0", # Reolink / Uniview
            "/live/ch00_0", # Xiaomi / Reolink
            "/h264Preview_01_main", # Swann
            "/live.sdp", # Axis / Bosch
            "/1", # Generic RTSP
            "/0"
        ]
        ffmpeg_exe = get_ffmpeg_path()
        system = platform.system().lower()
        flags = subprocess.CREATE_NO_WINDOW if system == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        
        for path in candidate_paths:
            test_url = f"rtsp://{username}:{password}@{ip}:554{path}" if username and password else f"rtsp://{ip}:554{path}"
            cmd = [
                ffmpeg_exe,
                "-hide_banner", "-loglevel", "error",
                "-rtsp_transport", "tcp",
                "-timeout", "6000000",
                "-i", test_url,
                "-t", "0.5",
                "-f", "null",
                "-"
            ]
            try:
                res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=8, creationflags=flags)
                err = res.stderr.decode(errors="ignore")
                bad_markers = ("404", "Not Found", "401", "403", "method DESCRIBE failed", "Invalid data", "Connection refused")
                if res.returncode == 0 and not any(m in err for m in bad_markers):
                    logger.info(f"Discovered valid RTSP stream URL for {ip}: {test_url}")
                    return test_url
            except Exception:
                continue
        return None

    def create_camera_info(self, ip: str, known_mac: str = "") -> CameraInfo:
        """Aggregates all metadata for a specific camera IP."""
        timestamp = datetime.datetime.utcnow().isoformat() + "Z"
        
        # If we already discovered and cached a valid RTSP stream for this IP, reuse it!
        if ip in self.cached_cameras and self.cached_cameras[ip].rtsp_url:
            cached_cam = self.cached_cameras[ip]
            cached_cam.discovery_timestamp = timestamp
            if not cached_cam.mac_address and known_mac:
                cached_cam.mac_address = known_mac
            return cached_cam
        
        mac = known_mac if known_mac else get_mac_from_arp(ip)
        
        username = settings.CAMERA_USERNAME or ""
        password = settings.CAMERA_PASSWORD or ""
        
        # We try to get ONVIF info
        onvif_info = self.onvif_service.get_camera_info(ip, user=username, password=password)
        rtsp_url = self.onvif_service.get_rtsp_uri(ip, user=username, password=password)
        
        # Inject credentials into RTSP URL if they exist and are not already there
        if rtsp_url and username and password:
            if f"{username}:{password}@" not in rtsp_url:
                rtsp_url = rtsp_url.replace("rtsp://", f"rtsp://{username}:{password}@")
                
        # Fallback: if ONVIF failed or returned None, test candidate RTSP URLs dynamically
        if not rtsp_url and username and password:
            logger.info(f"ONVIF URI retrieval failed for {ip}, searching candidate RTSP paths...")
            rtsp_url = self._find_working_rtsp_url(ip, username, password)
            if not rtsp_url:
                logger.warning(f"No verified RTSP stream URL found for {ip}; will retry on next scan.")
        
        vendor = onvif_info.get("vendor") if onvif_info else None
        model = onvif_info.get("model") if onvif_info else None
        
        cam_info = CameraInfo(
            ip_address=ip,
            mac_address=mac,
            vendor=vendor,
            model=model,
            hostname=None, 
            onvif_info=onvif_info,
            rtsp_url=rtsp_url,
            validation_status=False,
            discovery_timestamp=timestamp
        )
        if rtsp_url:
            self.cached_cameras[ip] = cam_info
        return cam_info
