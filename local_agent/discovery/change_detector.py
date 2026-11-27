from typing import Dict, List, Set, Tuple
from local_agent.models.data_models import CameraInfo
from local_agent.logging.logger import setup_logger

logger = setup_logger("change_detector")

class CameraChangeDetector:
    def __init__(self, miss_threshold: int = 3):
        # Maps IP address to CameraInfo for simple tracking
        self.known_cameras: Dict[str, CameraInfo] = {}
        # Tracks consecutive missed scans per IP to prevent rapid fluctuation
        self.missed_counts: Dict[str, int] = {}
        self.miss_threshold = miss_threshold

    def detect_changes(self, current_cameras: List[CameraInfo]) -> Tuple[List[CameraInfo], List[CameraInfo], List[CameraInfo]]:
        """
        Compares current scan results with known cameras.
        Returns (new_cameras, removed_cameras, changed_cameras)
        Uses debouncing so a camera must be missed for multiple scans before being removed.
        """
        # Using IP as primary key since some cameras might not have MAC initially
        current_map = {cam.ip_address: cam for cam in current_cameras}
        
        known_ips = set(self.known_cameras.keys())
        current_ips = set(current_map.keys())
        
        # Reset missed counts for devices present in current scan
        for ip in current_ips:
            self.missed_counts[ip] = 0

        # Increment missed count for missing devices
        truly_removed_ips = []
        for ip in (known_ips - current_ips):
            self.missed_counts[ip] = self.missed_counts.get(ip, 0) + 1
            if self.missed_counts[ip] >= self.miss_threshold:
                truly_removed_ips.append(ip)

        new_ips = current_ips - known_ips
        new_cameras = [current_map[ip] for ip in new_ips]
        removed_cameras = [self.known_cameras[ip] for ip in truly_removed_ips]
        
        changed_cameras = []
        for ip in known_ips.intersection(current_ips):
            known_cam = self.known_cameras[ip]
            current_cam = current_map[ip]
            
            # Check for changes
            if known_cam.mac_address != current_cam.mac_address or known_cam.rtsp_url != current_cam.rtsp_url:
                changed_cameras.append(current_cam)
                
        # Update known state: add new cameras, update existing cameras
        for ip in new_ips:
            self.known_cameras[ip] = current_map[ip]
        for ip in known_ips.intersection(current_ips):
            self.known_cameras[ip] = current_map[ip]
            
        # Clean up truly removed cameras
        for ip in truly_removed_ips:
            self.known_cameras.pop(ip, None)
            self.missed_counts.pop(ip, None)
        
        if new_cameras:
            logger.info(f"Detected {len(new_cameras)} new cameras.")
        if removed_cameras:
            logger.info(f"Detected {len(removed_cameras)} removed cameras.")
        if changed_cameras:
            logger.info(f"Detected changes in {len(changed_cameras)} cameras.")
            
        return new_cameras, removed_cameras, changed_cameras
