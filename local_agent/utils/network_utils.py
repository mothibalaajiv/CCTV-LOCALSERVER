import socket
import uuid
import platform
import struct
import ipaddress
import subprocess
import re
import psutil
from typing import List, Dict, Optional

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

def _normalize_mac(mac: str) -> str:
    cleaned = re.sub(r"[^a-fA-F0-9]", "", (mac or "")).lower()
    if len(cleaned) != 12:
        return ""
    if cleaned in ("000000000000", "ffffffffffff"):
        return ""
    first_byte = int(cleaned[:2], 16)
    if first_byte & 1:  # multicast / broadcast bit set
        return ""
    return ":".join(cleaned[i:i+2] for i in range(0, 12, 2))

def _classify_interface(iface_name: str) -> str:
    name_lower = iface_name.lower()
    if "*" in iface_name:
        return "ignore"
    ignore_terms = [
        "virtual", "vethernet", "hyper-v", "vmware", "vbox", "docker",
        "wsl", "loopback", "pseudo", "tun", "tap", "bluetooth",
        "wi-fi direct", "vpn", "expressvpn", "wireguard", "zerotier",
    ]
    if any(term in name_lower for term in ignore_terms):
        return "ignore"
    if any(term in name_lower for term in ["ethernet", "eth", "lan", "enp", "eno"]):
        return "ethernet"
    if any(term in name_lower for term in ["wi-fi", "wifi", "wlan", "wireless"]):
        return "wifi"
    return "other"

def _get_default_gateways_by_iface_ip() -> Dict[str, str]:
    """Maps local interface IPv4 -> Default Gateway IPv4 using the OS routing table / ipconfig."""
    gateways: Dict[str, str] = {}
    system = platform.system().lower()
    flags = subprocess.CREATE_NO_WINDOW if system == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0

    if system == "windows":
        try:
            res = subprocess.run(["route", "print", "-4", "0.0.0.0"], capture_output=True, text=True, timeout=5, creationflags=flags)
            for line in res.stdout.splitlines():
                m = re.match(r"^\s*0\.0\.0\.0\s+0\.0\.0\.0\s+(\d+\.\d+\.\d+\.\d+)\s+(\d+\.\d+\.\d+\.\d+)\s+\d+", line)
                if m:
                    gw_ip, iface_ip = m.group(1), m.group(2)
                    if iface_ip not in gateways:
                        gateways[iface_ip] = gw_ip
        except Exception:
            pass

        # Fallback: parse `ipconfig` in case an Ethernet adapter has a Default Gateway without a 0.0.0.0 active route
        try:
            res = subprocess.run(["ipconfig"], capture_output=True, text=True, timeout=5, creationflags=flags)
            cur_ipv4 = None
            reading_gw = False
            for line in res.stdout.splitlines():
                stripped = line.strip()
                if line and not line[0].isspace() and line.rstrip().endswith(":"):
                    cur_ipv4 = None
                    reading_gw = False
                    continue
                if "IPv4 Address" in line:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                    if m:
                        cur_ipv4 = m.group(1)
                    reading_gw = False
                elif "Default Gateway" in line:
                    m = re.search(r"(\d+\.\d+\.\d+\.\d+)", line)
                    if m and cur_ipv4 and cur_ipv4 not in gateways:
                        gateways[cur_ipv4] = m.group(1)
                    reading_gw = True
                elif reading_gw and cur_ipv4 and stripped:
                    m = re.match(r"^(\d+\.\d+\.\d+\.\d+)$", stripped)
                    if m and cur_ipv4 not in gateways:
                        gateways[cur_ipv4] = m.group(1)
                elif stripped:
                    reading_gw = False
        except Exception:
            pass
    else:
        try:
            res = subprocess.run(["ip", "route", "show", "default"], capture_output=True, text=True, timeout=5)
            for line in res.stdout.splitlines():
                m = re.search(r"default via (\d+\.\d+\.\d+\.\d+)", line)
                if m:
                    gateways.setdefault("default", m.group(1))
        except Exception:
            pass

    return gateways

def _arp_lookup_gateway_mac(gateway_ip: str, iface_ip: str = "") -> str:
    """Resolves gateway IP -> unicast MAC from ARP table (pinging once if needed)."""
    if not gateway_ip:
        return ""
    system = platform.system().lower()
    flags = subprocess.CREATE_NO_WINDOW if system == "windows" and hasattr(subprocess, "CREATE_NO_WINDOW") else 0

    def _query_arp() -> str:
        cmds = []
        if system == "windows":
            if iface_ip:
                cmds.append(["arp", "-a", "-N", iface_ip])
            cmds.append(["arp", "-a", gateway_ip])
        else:
            cmds.append(["arp", "-n", gateway_ip])

        pattern = re.compile(rf"^\s*{re.escape(gateway_ip)}\s+([0-9a-fA-F:\-]{{17}})\b")
        for cmd in cmds:
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=5, creationflags=flags)
                for line in res.stdout.splitlines():
                    m = pattern.match(line)
                    if m:
                        mac = _normalize_mac(m.group(1))
                        if mac:
                            return mac
            except Exception:
                continue
        return ""

    mac = _query_arp()
    if mac:
        return mac

    # Populate ARP cache by pinging the gateway once, then re-query
    try:
        ping_cmd = ["ping", "-n", "1", "-w", "800", gateway_ip] if system == "windows" else ["ping", "-c", "1", "-W", "1", gateway_ip]
        subprocess.run(ping_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3, creationflags=flags)
        return _query_arp()
    except Exception:
        return ""

def get_edge_hub_info() -> Dict[str, str]:
    """Detects the connected Edge Hub (site gateway router) MAC, IP, and subnet.
    Uses configured settings.LOCAL_SERVER_MAC ONLY when non-empty in .env; otherwise resolves
    the Default Gateway router MAC on the active Ethernet LAN interface (or Wi-Fi if no Ethernet)."""
    info = {
        "mac": "",
        "gateway_ip": "",
        "local_ip": "",
        "subnet": "",
        "interface": "",
    }

    configured_mac = ""
    configured_subnet_obj = None
    try:
        from local_agent.config.settings import settings
        raw_mac = (getattr(settings, "LOCAL_SERVER_MAC", None) or "").strip()
        if raw_mac:
            configured_mac = _normalize_mac(raw_mac) or raw_mac.replace("-", ":").lower()
        raw_sub = (getattr(settings, "LOCAL_SUBNET", None) or "").strip()
        if raw_sub and raw_sub.lower() != "auto":
            configured_subnet_obj = ipaddress.IPv4Network(raw_sub, strict=False)
    except Exception:
        pass

    try:
        stats = psutil.net_if_stats()
        gateways = _get_default_gateways_by_iface_ip()
        eth_candidates = []
        wifi_candidates = []

        for iface_name, addrs in psutil.net_if_addrs().items():
            if iface_name in stats and not stats[iface_name].isup:
                continue
            kind = _classify_interface(iface_name)
            if kind not in ("ethernet", "wifi"):
                continue

            for addr in addrs:
                if addr.family == socket.AF_INET and addr.address and not addr.address.startswith("127.") and not addr.address.startswith("169.254."):
                    try:
                        net = ipaddress.IPv4Network(f"{addr.address}/{addr.netmask}", strict=False) if addr.netmask else ipaddress.IPv4Network(f"{addr.address}/24", strict=False)
                    except Exception:
                        continue

                    gw_ip = gateways.get(addr.address) or gateways.get("default") or ""
                    # If an active Ethernet interface has no OS default route (isolated LAN), probe network .1 router
                    if not gw_ip and kind == "ethernet":
                        gw_ip = str(net.network_address + 1)

                    if not gw_ip:
                        continue

                    matches_cfg = 1 if (configured_subnet_obj and ipaddress.IPv4Address(addr.address) in configured_subnet_obj) else 0
                    is_192 = 1 if str(net).startswith("192.168.") else 0
                    has_explicit_route = 1 if addr.address in gateways else 0
                    score = (matches_cfg, has_explicit_route, is_192)
                    entry = {
                        "score": score,
                        "interface": iface_name,
                        "local_ip": addr.address,
                        "gateway_ip": gw_ip,
                        "subnet": str(net),
                    }
                    if kind == "ethernet":
                        eth_candidates.append(entry)
                    else:
                        wifi_candidates.append(entry)

        ordered = sorted(eth_candidates, key=lambda x: x["score"], reverse=True) + \
                  sorted(wifi_candidates, key=lambda x: x["score"], reverse=True)

        for cand in ordered:
            mac = configured_mac or _arp_lookup_gateway_mac(cand["gateway_ip"], cand["local_ip"])
            if mac or not eth_candidates:
                info["mac"] = mac
                info["gateway_ip"] = cand["gateway_ip"]
                info["local_ip"] = cand["local_ip"]
                info["subnet"] = cand["subnet"]
                info["interface"] = cand["interface"]
                if mac:
                    return info
    except Exception:
        pass

    if configured_mac:
        info["mac"] = configured_mac
    return info

def get_mac_address() -> str:
    """Returns the connected Edge Hub (router/gateway) MAC address, or empty string if none detected."""
    return get_edge_hub_info().get("mac", "")

def get_os_info() -> str:
    """Returns basic OS information."""
    return f"{platform.system()} {platform.release()} ({platform.machine()})"

def get_local_subnet() -> str:
    """Dynamically determines the local subnet of the connected Edge Hub / Ethernet interface."""
    import logging
    logger = logging.getLogger("network_utils")

    try:
        hub = get_edge_hub_info()
        if hub.get("subnet"):
            return hub["subnet"]
    except Exception as e:
        logger.debug(f"Edge hub subnet resolution fallback: {e}")

    try:
        stats = psutil.net_if_stats()
        candidates = []
        for iface_name, addrs in psutil.net_if_addrs().items():
            if iface_name in stats and not stats[iface_name].isup:
                continue
            if _classify_interface(iface_name) != "ethernet":
                continue
            for addr in addrs:
                if addr.family == socket.AF_INET and not addr.address.startswith("127.") and not addr.address.startswith("169.254."):
                    if addr.netmask:
                        network = ipaddress.IPv4Network(f"{addr.address}/{addr.netmask}", strict=False)
                        candidates.append((iface_name, str(network)))

        if candidates:
            for iface, net in candidates:
                if net.startswith("192.168."):
                    return net
            return candidates[0][1]
    except Exception as e:
        logger.error(f"Error finding Ethernet interface: {e}")

    return "192.168.1.0/24"

def get_ips_in_subnet(subnet_cidr: str) -> List[str]:
    """Given a subnet like 192.168.1.0/24, return list of all host IP strings in it."""
    try:
        network = ipaddress.ip_network(subnet_cidr, strict=False)
        return [str(ip) for ip in network.hosts()]
    except Exception:
        return []
