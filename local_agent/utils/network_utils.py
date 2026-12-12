import socket
import uuid
import platform
import struct
import ipaddress
import psutil
from typing import List

def get_local_ip() -> str:
    """Attempts to find the best local IP by connecting to a public DNS."""
    try:
        # We don't actually connect to the internet, just use UDP to figure out routing
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"

def get_mac_address() -> str:
    """Returns the configured LOCAL_SERVER_MAC (if set in .env) or the local machine's physical NIC MAC."""
    try:
        import re
        from local_agent.config.settings import settings
        configured = (getattr(settings, "LOCAL_SERVER_MAC", None) or "").strip()
        if configured:
            cleaned = re.sub(r"[^a-fA-F0-9]", "", configured).lower()
            if len(cleaned) == 12:
                return ":".join(cleaned[i:i+2] for i in range(0, 12, 2))
            return configured.replace("-", ":").lower()
    except Exception:
        pass

    try:
        # First priority: Look for physical Ethernet interface
        for iface_name, addrs in psutil.net_if_addrs().items():
            name_lower = iface_name.lower()
            if "*" in iface_name:
                continue
            if any(term in name_lower for term in ["ethernet", "eth", "lan", "enp", "eno"]):
                if not any(term in name_lower for term in ["virtual", "vethernet", "pseudo", "loopback", "tun", "tap", "wi-fi", "wlan", "bluetooth"]):
                    for addr in addrs:
                        if addr.family == psutil.AF_LINK and addr.address:
                            clean_mac = addr.address.replace("-", ":").lower()
                            if len(clean_mac.split(":")) == 6 and not clean_mac.startswith("02:"):
                                return clean_mac

        # Second priority: Any non-virtual, non-wireless link
        for iface_name, addrs in psutil.net_if_addrs().items():
            name_lower = iface_name.lower()
            if "*" in iface_name:
                continue
            if not any(term in name_lower for term in ["virtual", "vethernet", "loopback", "pseudo", "tun", "tap", "bluetooth", "wi-fi", "wireless", "wlan"]):
                for addr in addrs:
                    if addr.family == psutil.AF_LINK and addr.address:
                        clean_mac = addr.address.replace("-", ":").lower()
                        if len(clean_mac.split(":")) == 6 and not clean_mac.startswith("02:"):
                            return clean_mac
    except Exception:
        pass
    mac = uuid.getnode()
    return ":".join(["{:02x}".format((mac >> elements) & 0xff) for elements in range(40, -1, -8)])

def get_os_info() -> str:
    """Returns basic OS information."""
    return f"{platform.system()} {platform.release()} ({platform.machine()})"

def get_local_subnet() -> str:
    """Dynamically determines the local subnet by scanning Ethernet/LAN interfaces."""
    import logging
    logger = logging.getLogger("network_utils")
    
    try:
        stats = psutil.net_if_stats()
        
        # First priority: Look for active Ethernet interfaces with a valid IPv4
        candidates = []
        for iface_name, addrs in psutil.net_if_addrs().items():
            if iface_name in stats and not stats[iface_name].isup:
                continue
                
            name_lower = iface_name.lower()
            # Explicitly ignore Wi-Fi/Wireless and virtual interfaces
            if any(term in name_lower for term in ["wi-fi", "wireless", "wlan", "loopback", "virtual", "vethernet", "bluetooth"]):
                continue
                
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127.") and not addr.address.startswith("169.254."):
                    netmask = addr.netmask
                    if netmask:
                        network = ipaddress.IPv4Network(f"{addr.address}/{netmask}", strict=False)
                        candidates.append((iface_name, str(network)))

        # If we found any candidate Ethernet interfaces, pick the best one (prefer 192.168.x.x)
        if candidates:
            for iface, net in candidates:
                if net.startswith("192.168."):
                    return net
            return candidates[0][1]
    except Exception as e:
        logger.error(f"Error finding Ethernet interface: {e}")
        pass
        
    return "192.168.1.0/24"

def get_ips_in_subnet(subnet_cidr: str) -> List[str]:
    """Given a subnet like 192.168.1.0/24, return list of all host IP strings in it."""
    try:
        network = ipaddress.ip_network(subnet_cidr, strict=False)
        return [str(ip) for ip in network.hosts()]
    except Exception:
        return []
