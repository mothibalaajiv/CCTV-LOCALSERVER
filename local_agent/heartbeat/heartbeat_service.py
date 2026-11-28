import datetime
from typing import List
from local_agent.cloud.api_client import CloudAPIClient
from local_agent.models.data_models import HeartbeatPayload
from local_agent.logging.logger import setup_logger

logger = setup_logger("heartbeat")

class HeartbeatService:
    def __init__(self, api_client: CloudAPIClient, mac_address: str):
        self.api_client = api_client
        self.mac_address = mac_address
        self.last_active_streams: List[str] = []

    def send_heartbeat(self, online_cameras_count: int, agent_status: str = "active") -> List[str]:
        """
        Sends a periodic heartbeat to the cloud.
        Returns the list of active camera streams requested by viewers on the cloud server.
        """
        timestamp = datetime.datetime.utcnow().isoformat() + "Z"
        payload = HeartbeatPayload(
            local_server_mac=self.mac_address,
            online_cameras_count=online_cameras_count,
            agent_status=agent_status,
            timestamp=timestamp
        )
        
        logger.debug("Sending heartbeat...")
        response = self.api_client.post("/heartbeat", payload.model_dump())
        if response is not None and isinstance(response, dict):
            logger.debug(f"Heartbeat successful. Response: {response}")
            self.last_active_streams = response.get("active_streams", [])
            return self.last_active_streams
            
        logger.warning("Heartbeat failed or returned non-dict response.")
        return []
