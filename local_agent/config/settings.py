import os
import sys
from pydantic_settings import BaseSettings, SettingsConfigDict
from typing import Optional

def get_env_file_path() -> str:
    """
    Returns the absolute path to the .env file.
    If running as a compiled PyInstaller executable, it looks in the same folder as the .exe.
    If running from source, it looks in the root of local_agent.
    """
    if getattr(sys, 'frozen', False):
        # Running as compiled executable
        base_dir = os.path.dirname(sys.executable)
    else:
        # Running from source (local_agent/config/settings.py)
        base_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    return os.path.join(base_dir, ".env")

class Settings(BaseSettings):
    CLOUD_API_URL: str = "http://104.251.214.117:8000/api"
    CLOUD_API_KEY: Optional[str] = None
    HEALTH_CHECK_INTERVAL: int = 60
    DISCOVERY_INTERVAL: int = 300
    HEARTBEAT_INTERVAL: int = 30
    RETRY_COUNT: int = 3
    TIMEOUT_SECONDS: int = 10
    LOG_LEVEL: str = "INFO"
    LOCAL_SUBNET: Optional[str] = None
    LOCAL_SERVER_MAC: Optional[str] = "bc:0f:f3:d9:6b:6b"
    CLOUD_SSH_HOST: Optional[str] = None
    CLOUD_SSH_USER: Optional[str] = None
    CLOUD_SSH_PASSWORD: Optional[str] = None
    CLOUD_RTSP_PORT: int = 443
    CAMERA_USERNAME: Optional[str] = None
    CAMERA_PASSWORD: Optional[str] = None
    MONGO_URI: Optional[str] = None

    model_config = SettingsConfigDict(env_file=get_env_file_path(), env_file_encoding="utf-8")

settings = Settings()
