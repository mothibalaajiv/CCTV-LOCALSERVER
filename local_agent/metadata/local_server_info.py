import datetime
import socket
from local_agent.models.data_models import LocalServerInfo
from local_agent.utils.network_utils import get_local_ip, get_edge_hub_info, get_os_info

from local_agent.config.settings import settings

AGENT_VERSION = "1.0.0"

class LocalServerMetadataService:
    @staticmethod
    def get_server_info() -> LocalServerInfo:
        """Collects connected Edge Hub (gateway router) metadata."""
        hub = get_edge_hub_info()
        return LocalServerInfo(
            mac_address=hub.get("mac", ""),
            hostname=socket.gethostname(),
            ip_address=hub.get("gateway_ip") or hub.get("local_ip") or get_local_ip(),
            os_information=get_os_info(),
            agent_version=AGENT_VERSION,
            timestamp=datetime.datetime.utcnow().isoformat() + "Z"
        )
