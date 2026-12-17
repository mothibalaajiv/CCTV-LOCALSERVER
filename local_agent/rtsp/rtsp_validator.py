import socket
from urllib.parse import urlparse
from local_agent.logging.logger import setup_logger

logger = setup_logger("rtsp_validator")

class RTSPValidator:
    @staticmethod
    def validate_url(rtsp_url: str, timeout: int = 5) -> bool:
        """Validates an RTSP URL by attempting to open a TCP connection to its host/port."""
        if not rtsp_url:
            return False
            
        try:
            parsed = urlparse(rtsp_url)
            host = parsed.hostname
            port = parsed.port or 554
            
            if not host:
                return False

            port_part = f":{parsed.port}" if parsed.port else ""
            query_part = f"?{parsed.query}" if parsed.query else ""
            safe_url = f"rtsp://{host}{port_part}{parsed.path or '/'}{query_part}"

            with socket.create_connection((host, port), timeout=timeout) as s:
                # Send OPTIONS first, then DESCRIBE without creds (401/200 proves path exists, 404 proves wrong path)
                options_req = f"OPTIONS {safe_url} RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: CCTV-Agent\r\n\r\n"
                s.sendall(options_req.encode('utf-8'))
                response = s.recv(1024).decode('utf-8', errors='ignore')
                if not response.startswith("RTSP/1."):
                    return False

                describe_req = f"DESCRIBE {safe_url} RTSP/1.0\r\nCSeq: 2\r\nAccept: application/sdp\r\nUser-Agent: CCTV-Agent\r\n\r\n"
                s.sendall(describe_req.encode('utf-8'))
                desc_resp = s.recv(1024).decode('utf-8', errors='ignore')
                first_line = desc_resp.splitlines()[0] if desc_resp else ""
                if "404" in first_line or "Not Found" in first_line:
                    return False
                return True
        except Exception as e:
            logger.debug(f"RTSP validation failed for {rtsp_url}: {e}")
            return False
