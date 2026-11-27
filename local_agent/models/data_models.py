from pydantic import BaseModel, Field
from typing import Optional, List, Dict, Any

class CameraInfo(BaseModel):
    ip_address: str
    mac_address: str
    vendor: Optional[str] = None
    model: Optional[str] = None
    hostname: Optional[str] = None
    onvif_info: Optional[Dict[str, Any]] = None
    rtsp_url: Optional[str] = None
    validation_status: bool = False
    discovery_timestamp: str
    camera_code: Optional[str] = None
    location_name: Optional[str] = None
    observed_mac: Optional[str] = None
    registered_mac: Optional[str] = None

class LocalServerInfo(BaseModel):
    mac_address: str
    hostname: str
    ip_address: str
    os_information: str
    agent_version: str
    timestamp: str

class CloudMetadataPayload(BaseModel):
    local_server_mac: str
    local_server_info: LocalServerInfo
    cameras: List[CameraInfo]
    timestamp: str

class HeartbeatPayload(BaseModel):
    local_server_mac: str
    online_cameras_count: int
    agent_status: str
    timestamp: str

class CloudHealthStatus(BaseModel):
    api_status: bool
    metadata_status: bool
    stream_receiver_status: bool
    hls_status: bool
    database_status: bool

class CameraDiagnosticInfo(BaseModel):
    camera_mac: str
    camera_ip: str
    camera_code: Optional[str] = None
    location_name: Optional[str] = None
    rtsp_url: Optional[str] = None
    ping_status: bool = False
    rtsp_reachable: bool = False
    recording_status: str = "stopped"
    cloud_push_status: str = "stopped"
    error_message: Optional[str] = None
    current_footage_name: Optional[str] = None
    last_checked: str

class ServerDiagnosticsPayload(BaseModel):
    local_server_mac: str
    local_server_ip: str
    hostname: str
    cpu_usage_percent: float
    memory_usage_percent: float
    disk_free_gb: float
    disk_total_gb: float
    uptime_seconds: float
    active_recordings_count: int
    active_cloud_streams_count: int
    ffmpeg_process_count: int
    agent_status: str
    cameras: List[CameraDiagnosticInfo]
    timestamp: str
