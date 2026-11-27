import sys
import os

# Add local_agent parent directory to sys.path
sys.path.insert(0, r"D:\CCTV-LOCALSERVER")

from local_agent.main import LocalServerAgent
from local_agent.config.settings import settings

print(f"Loaded settings. CLOUD_RTSP_PORT: {getattr(settings, 'CLOUD_RTSP_PORT', 'N/A')}")
print(f"CLOUD_SSH_HOST: {settings.CLOUD_SSH_HOST}")

agent = LocalServerAgent()
print(f"Agent initialized successfully. Server MAC: {agent.local_server_info.mac_address}")
print("Starting agent...")
agent.start()
