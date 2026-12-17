import re
import time
import datetime
from typing import Optional, List, Dict, Any
import certifi
import requests
from pymongo import MongoClient
from local_agent.config.settings import settings
from local_agent.logging.logger import setup_logger

logger = setup_logger("mongo_client")

def normalize_mac(mac: str) -> Optional[str]:
    """
    Normalizes a MAC address:
    - Converts hexadecimal characters to lowercase.
    - Strips whitespace, hyphens, colons, tabs, and dots.
    - Validates that the address contains exactly six hexadecimal octets (12 hex digits).
    - Returns canonical representation: 'aa:bb:cc:dd:ee:ff'
    Returns None if the MAC address is invalid.
    """
    if not mac or not isinstance(mac, str):
        return None
    cleaned = re.sub(r'[^a-fA-F0-9]', '', mac).lower()
    if len(cleaned) != 12:
        return None
    return ":".join(cleaned[i:i+2] for i in range(0, 12, 2))

def get_mac_suffix(mac: str, octet_count: int = 3) -> Optional[str]:
    """
    Extracts the last N hexadecimal octets of a MAC address (default last 3 octets).
    Returns canonical format, e.g. 'f6:d3:86'.
    """
    norm = normalize_mac(mac)
    if not norm:
        return None
    octets = norm.split(":")
    if len(octets) != 6 or octet_count > 6 or octet_count <= 0:
        return None
    return ":".join(octets[-octet_count:])

class MongoService:
    def __init__(self):
        self.client = None
        self.db = None
        self.collection = None
        self.pending_collection = None
        self._cache: Dict[str, Dict[str, Any]] = {}  # clean_mac -> dict
        self._registered_cameras: List[Dict[str, Any]] = []
        self._last_connect_attempt: float = 0.0

        if settings.MONGO_URI:
            self._connect()
        else:
            logger.warning("MONGO_URI not set. Local recording based on MongoDB locations will be disabled.")

    @staticmethod
    def _resolve_srv_via_doh(srv_uri: str) -> Optional[str]:
        """Resolves a mongodb+srv:// URI to a direct mongodb:// URI using DNS-over-HTTPS
        when local/hotspot networks block UDP port 53 DNS."""
        m = re.match(r"^mongodb\+srv://([^:]+):([^@]+)@([^/?]+)(.*)$", srv_uri.strip())
        if not m:
            return None
        user, pwd, host, rest = m.groups()
        doh_endpoints = [
            f"https://dns.google/resolve?name=_mongodb._tcp.{host}&type=SRV",
            f"https://cloudflare-dns.com/dns-query?name=_mongodb._tcp.{host}&type=SRV",
        ]
        srv_answers = None
        for url in doh_endpoints:
            try:
                r = requests.get(url, headers={"Accept": "application/dns-json"}, timeout=6)
                if r.status_code == 200:
                    ans = r.json().get("Answer") or []
                    if ans:
                        srv_answers = ans
                        break
            except Exception:
                continue

        if not srv_answers:
            return None

        hosts_list = []
        for a in srv_answers:
            parts = str(a.get("data", "")).split()
            if len(parts) >= 4:
                hosts_list.append(f"{parts[3].rstrip('.')}:{parts[2]}")
        if not hosts_list:
            return None

        txt_opts = ""
        for txt_url in [
            f"https://dns.google/resolve?name={host}&type=TXT",
            f"https://cloudflare-dns.com/dns-query?name={host}&type=TXT",
        ]:
            try:
                r = requests.get(txt_url, headers={"Accept": "application/dns-json"}, timeout=5)
                if r.status_code == 200:
                    ans = r.json().get("Answer") or []
                    if ans:
                        txt_opts = "&".join(str(a.get("data", "")).strip('"') for a in ans)
                        break
            except Exception:
                continue

        sep = "&" if "?" in rest else "?"
        direct = f"mongodb://{user}:{pwd}@{','.join(hosts_list)}{rest}"
        if txt_opts:
            direct += f"{sep}{txt_opts}"
            sep = "&"
        if "tls=" not in direct.lower() and "ssl=" not in direct.lower():
            direct += f"{sep}tls=true"
        return direct

    def _connect(self) -> bool:
        """Connects (or reconnects) to MongoDB, with DNS-over-HTTPS SRV fallback."""
        if not settings.MONGO_URI:
            return False
        self._last_connect_attempt = time.time()

        # Configure public DNS fallback alongside OS resolvers for dnspython
        try:
            import dns.resolver
            res = dns.resolver.Resolver(configure=True)
            for ns in ["8.8.8.8", "1.1.1.1"]:
                if ns not in res.nameservers:
                    res.nameservers.append(ns)
            res.lifetime = 8
            res.timeout = 4
            dns.resolver.default_resolver = res
        except Exception:
            pass

        uris_to_try = [("primary URI", settings.MONGO_URI)]
        last_err = None
        for label, uri in uris_to_try:
            try:
                client = MongoClient(
                    uri,
                    tlsCAFile=certifi.where(),
                    serverSelectionTimeoutMS=10000,
                    connectTimeoutMS=10000,
                )
                client.admin.command("ping")
                self.client = client
                self.db = self.client.get_database("vms_db")
                self.collection = self.db.get_collection("cameras")
                self.pending_collection = self.db.get_collection("pending_discoveries")
                logger.info(f"Successfully connected to MongoDB ({label}).")
                self._preload_cache()
                return True
            except Exception as e:
                last_err = e
                if label == "primary URI" and settings.MONGO_URI.startswith("mongodb+srv://"):
                    direct_uri = self._resolve_srv_via_doh(settings.MONGO_URI)
                    if direct_uri:
                        logger.info("UDP DNS/primary connection failed; retrying MongoDB via DNS-over-HTTPS...")
                        uris_to_try.append(("DoH fallback", direct_uri))

        logger.error(f"Failed to connect to MongoDB: {last_err}")
        self.client = None
        self.db = None
        self.collection = None
        self.pending_collection = None
        return False

    def _preload_cache(self):
        """Pre-loads camera registration data into memory for offline resiliency."""
        if self.collection is None:
            return
        try:
            self._registered_cameras = []
            for cam in self.collection.find({}):
                raw_mac = cam.get("mac_address", "")
                norm_mac = normalize_mac(raw_mac)
                if not norm_mac:
                    continue

                raw_aliases = cam.get("mac_aliases", [])
                norm_aliases = [normalize_mac(a) for a in raw_aliases if normalize_mac(a)]

                info = {
                    "_id": str(cam.get("_id", "")),
                    "camera_code": str(cam.get("camera_code", "")),
                    "location_name": cam.get("location_name", "unknown"),
                    "registered_mac": norm_mac,
                    "mac_aliases": norm_aliases
                }
                self._registered_cameras.append(info)
                
                # Cache under canonical registered MAC
                self._cache[norm_mac] = info
                # Also cache under clean stripped hex (e.g. 8e86ddf6d386)
                self._cache[norm_mac.replace(":", "")] = info
                
                # Cache under all registered aliases
                for alias in norm_aliases:
                    self._cache[alias] = info
                    self._cache[alias.replace(":", "")] = info

            logger.info(
                f"Preloaded {len(self._registered_cameras)} registered cameras "
                f"({len(self._cache)} lookup mappings) from MongoDB into cache."
            )
        except Exception as e:
            logger.warning(f"Could not preload MongoDB cache: {e}")

    def _record_pending_discovery(
        self,
        discovered_mac: str,
        suffix: Optional[str] = None,
        ip_address: Optional[str] = None,
        status: str = "pending",
        candidate_codes: Optional[List[str]] = None,
        reason: str = ""
    ):
        """
        Records an unresolved or ambiguous discovered camera into the pending_discoveries collection
        instead of creating a duplicate permanent camera record.
        """
        if self.db is None:
            return
        try:
            now_iso = datetime.datetime.utcnow().isoformat() + "Z"
            update_data: Dict[str, Any] = {
                "discovered_mac": discovered_mac,
                "suffix": suffix,
                "ip_address": ip_address,
                "status": status,
                "reason": reason,
                "last_seen": now_iso
            }
            if candidate_codes is not None:
                update_data["candidate_camera_codes"] = candidate_codes

            self.pending_collection.update_one(
                {"discovered_mac": discovered_mac},
                {
                    "$set": update_data,
                    "$setOnInsert": {"first_seen": now_iso}
                },
                upsert=True
            )
            logger.info(f"Recorded discovery for {discovered_mac} in pending_discoveries (status: {status}).")
        except Exception as e:
            logger.error(f"Error recording pending discovery for {discovered_mac}: {e}")

    def get_camera_location(self, mac_address: str) -> Optional[str]:
        """Query the database to get the location_name for a given MAC address."""
        info = self.get_camera_db_info(mac_address)
        return info.get("location_name") if info else None

    def get_camera_db_info(self, mac_address: str, ip_address: Optional[str] = None) -> Optional[dict]:
        """
        Performs camera lookup using:
        1. Exact MAC address match (or alias match).
        2. MAC suffix matching fallback (last 3 hexadecimal octets).
           - If exactly 1 registered camera matches: candidate matched, associate verified MAC as alias,
             preserve permanent camera ID, camera code, location name, and cloud references.
           - If multiple cameras match: marked ambiguous, recorded in pending_discoveries, returns None.
           - If 0 cameras match: recorded in pending_discoveries, returns None.
        """
        norm_mac = normalize_mac(mac_address)
        if not norm_mac:
            logger.warning(f"Invalid MAC address format provided: {mac_address}")
            return None

        clean_hex = norm_mac.replace(":", "")

        # -------------------------------------------------------------
        # STEP 1: Search for an exact MAC address match (or known alias)
        # -------------------------------------------------------------
        # Check in-memory cache first
        if norm_mac in self._cache:
            cached_info = dict(self._cache[norm_mac])
            cached_info["matched_via"] = "exact" if cached_info.get("registered_mac") == norm_mac else "alias"
            return cached_info
        if clean_hex in self._cache:
            cached_info = dict(self._cache[clean_hex])
            cached_info["matched_via"] = "exact" if cached_info.get("registered_mac") == norm_mac else "alias"
            return cached_info

        # Check MongoDB collection for exact match or alias
        if self.collection is not None:
            try:
                camera = self.collection.find_one({
                    "$or": [
                        {"mac_address": norm_mac},
                        {"mac_aliases": norm_mac},
                        {"mac_address": {"$regex": f"^\\s*{re.escape(norm_mac)}\\s*$", "$options": "i"}}
                    ]
                })
                if camera:
                    reg_mac = normalize_mac(camera.get("mac_address", "")) or norm_mac
                    info = {
                        "_id": str(camera.get("_id", "")),
                        "camera_code": str(camera.get("camera_code", "")),
                        "location_name": camera.get("location_name", "unknown"),
                        "registered_mac": reg_mac,
                        "matched_via": "exact" if reg_mac == norm_mac else "alias"
                    }
                    self._cache[norm_mac] = info
                    self._cache[clean_hex] = info
                    self._cache[reg_mac] = info
                    self._cache[reg_mac.replace(":", "")] = info

                    if ip_address:
                        try:
                            self.collection.update_one(
                                {"_id": camera["_id"]},
                                {"$set": {"current_ip": ip_address, "updated_at": datetime.datetime.utcnow()}}
                            )
                        except Exception:
                            pass
                    return info
            except Exception as e:
                logger.error(f"Error querying MongoDB for exact match on MAC {norm_mac}: {e}")

        # -------------------------------------------------------------
        # STEP 2: Suffix fallback matching (last 3 hexadecimal octets)
        # -------------------------------------------------------------
        discovered_suffix = get_mac_suffix(norm_mac, octet_count=3)
        if not discovered_suffix:
            return None

        # Search registered cameras in MongoDB
        candidate_records = []
        if self.collection is not None:
            try:
                for cam in self.collection.find({}):
                    cam_reg_mac = normalize_mac(cam.get("mac_address", ""))
                    if cam_reg_mac and get_mac_suffix(cam_reg_mac, octet_count=3) == discovered_suffix:
                        candidate_records.append(cam)
            except Exception as e:
                logger.error(f"Error querying candidates by suffix from MongoDB: {e}")

        # Fallback to in-memory registered list if MongoDB query was empty/errored
        if not candidate_records and self._registered_cameras:
            for cam in self._registered_cameras:
                cam_reg_mac = cam.get("registered_mac", "")
                if cam_reg_mac and get_mac_suffix(cam_reg_mac, octet_count=3) == discovered_suffix:
                    candidate_records.append(cam)

        match_count = len(candidate_records)

        # -------------------------------------------------------------
        # STEP 3: Exactly ONE registered camera matches suffix -> Candidate matched
        # -------------------------------------------------------------
        if match_count == 1:
            candidate = candidate_records[0]
            reg_mac = normalize_mac(candidate.get("mac_address") or candidate.get("registered_mac", ""))
            cam_code = str(candidate.get("camera_code", ""))
            location_name = candidate.get("location_name", "unknown")
            cam_id_str = str(candidate.get("_id", ""))

            logger.info(
                f"MAC suffix match found! Discovered MAC {norm_mac} matched registered camera {reg_mac} "
                f"(Code: {cam_code}, Location: {location_name}) via suffix '{discovered_suffix}'."
            )

            # Preserve permanent camera ID and associate newly verified MAC address as an alias
            info = {
                "_id": cam_id_str,
                "camera_code": cam_code,
                "location_name": location_name,
                "registered_mac": reg_mac,
                "matched_via": "suffix_fallback"
            }

            # Update in-memory cache immediately
            self._cache[norm_mac] = info
            self._cache[clean_hex] = info
            if reg_mac:
                self._cache[reg_mac] = info
                self._cache[reg_mac.replace(":", "")] = info

            # Persist association and audit record in MongoDB
            if self.collection is not None and "_id" in candidate:
                try:
                    audit_entry = {
                        "mac": norm_mac,
                        "registered_mac": reg_mac,
                        "matched_via": "suffix_fallback",
                        "suffix": discovered_suffix,
                        "observed_ip": ip_address,
                        "timestamp": datetime.datetime.utcnow().isoformat() + "Z"
                    }
                    update_doc: Dict[str, Any] = {
                        "$addToSet": {"mac_aliases": norm_mac},
                        "$push": {"mac_history": audit_entry},
                        "$set": {
                            "updated_at": datetime.datetime.utcnow()
                        }
                    }
                    if ip_address:
                        update_doc["$set"]["current_ip"] = ip_address

                    self.collection.update_one({"_id": candidate["_id"]}, update_doc)
                    logger.info(f"Associated MAC alias {norm_mac} and recorded audit history for camera {cam_code}.")
                except Exception as e:
                    logger.error(f"Failed to persist MAC alias and audit trail in MongoDB for {cam_code}: {e}")

            return info

        # -------------------------------------------------------------
        # STEP 4: Multiple cameras share the same suffix -> Ambiguous
        # -------------------------------------------------------------
        if match_count > 1:
            candidate_codes = [str(c.get("camera_code", "")) for c in candidate_records]
            logger.warning(
                f"Ambiguous MAC suffix match for {norm_mac} (suffix: '{discovered_suffix}'). "
                f"Matches {match_count} registered cameras: {candidate_codes}. Refusing to select arbitrarily."
            )
            self._record_pending_discovery(
                discovered_mac=norm_mac,
                suffix=discovered_suffix,
                ip_address=ip_address,
                status="ambiguous",
                candidate_codes=candidate_codes,
                reason=f"Multiple registered cameras matched suffix {discovered_suffix}: {candidate_codes}"
            )
            return None

        # -------------------------------------------------------------
        # STEP 5: Zero registered cameras match -> Unresolved
        # -------------------------------------------------------------
        logger.info(
            f"Camera {norm_mac} (suffix: '{discovered_suffix}') not found in DB. "
            "Creating a pending discovery instead of a duplicate camera record."
        )
        self._record_pending_discovery(
            discovered_mac=norm_mac,
            suffix=discovered_suffix,
            ip_address=ip_address,
            status="pending",
            candidate_codes=[],
            reason="No registered camera matched full MAC address or suffix"
        )
        return None

    def update_camera_stream_status(self, mac_or_code: str, stream_status: str, ip_address: Optional[str] = None):
        """
        Updates camera stream_status in MongoDB cameras collection and updates streams collection.
        Status: 'online' or 'offline'
        """
        if self.db is None or self.collection is None:
            return
        try:
            norm_mac = normalize_mac(mac_or_code)
            # Find the camera document
            query = {}
            if norm_mac:
                query = {"$or": [{"mac_address": norm_mac}, {"mac_aliases": norm_mac}]}
            else:
                query = {"camera_code": str(mac_or_code)}

            camera_doc = self.collection.find_one(query)
            if not camera_doc:
                return

            cam_code = str(camera_doc.get("camera_code", ""))
            reg_mac = camera_doc.get("mac_address", "")
            now = datetime.datetime.utcnow()

            # 1. Update cameras collection
            cam_update: Dict[str, Any] = {
                "stream_status": stream_status,
                "updated_at": now
            }
            if ip_address:
                cam_update["current_ip"] = ip_address
            self.collection.update_one({"_id": camera_doc["_id"]}, {"$set": cam_update})

            # 2. Update streams collection
            streams_col = self.db.get_collection("streams")
            stream_state = "active" if stream_status == "online" else "inactive"
            stream_update: Dict[str, Any] = {
                "status": stream_state,
                "last_seen": now,
                "updated_at": now
            }
            if ip_address:
                stream_update["camera_ip"] = ip_address
            if reg_mac:
                stream_update["camera_mac"] = reg_mac
            streams_col.update_many({"camera_code": cam_code}, {"$set": stream_update})

            # 3. Touch local_servers timestamp only if the server is already active (never force is_active=True)
            servers_col = self.db.get_collection("local_servers")
            from local_agent.utils.network_utils import get_mac_address
            target_mac = normalize_mac(getattr(settings, "LOCAL_SERVER_MAC", None) or get_mac_address())
            if target_mac:
                for srv in servers_col.find({"is_active": True}):
                    if normalize_mac(srv.get("mac_address", "")) == target_mac:
                        servers_col.update_one({"_id": srv["_id"]}, {"$set": {"updated_at": now}})

            logger.info(f"Updated stream_status to '{stream_status}' for camera {cam_code} in MongoDB.")
        except Exception as e:
            logger.error(f"Failed to update camera stream status in MongoDB for {mac_or_code}: {e}")

    def get_server_auth_status(self, server_mac: str) -> Dict[str, Any]:
        """Checks whether the local server MAC is registered, active, and mapped to an active site.
        Fails closed (authorized=False) if DB is unavailable or any check fails."""
        result = {
            "authorized": False,
            "reason": "Database connection unavailable",
            "server_id": None,
            "site_id": None,
            "site_name": None,
        }
        if self.db is None:
            if (time.time() - getattr(self, "_last_connect_attempt", 0.0)) >= 10.0:
                self._connect()
            if self.db is None:
                return result

        norm_mac = normalize_mac(server_mac or "")
        if not norm_mac:
            result["reason"] = "Invalid or empty Edge Hub MAC address"
            return result

        try:
            servers_col = self.db.get_collection("local_servers")
            matched_srv = None
            for srv in servers_col.find({}):
                if normalize_mac(srv.get("mac_address", "")) == norm_mac:
                    matched_srv = srv
                    break

            if not matched_srv:
                result["reason"] = f"Edge Hub MAC {norm_mac} is not registered in local_servers"
                return result

            server_id = str(matched_srv.get("server_id", "")).strip()
            result["server_id"] = server_id

            if matched_srv.get("is_active") is not True:
                result["reason"] = f"Edge Hub #{server_id} ({norm_mac}) is deactivated"
                return result

            sites_col = self.db.get_collection("sites")
            matched_site = None
            for site in sites_col.find({}):
                if str(site.get("local_server_id", "")).strip() == server_id:
                    matched_site = site
                    if site.get("status", "active") == "active":
                        break

            if not matched_site:
                result["reason"] = f"Edge Hub #{server_id} ({norm_mac}) is not assigned to any site"
                return result

            if matched_site.get("status", "active") != "active":
                result["reason"] = f"Assigned site #{matched_site.get('site_id')} is not active"
                return result

            site_id_str = str(matched_site.get("site_id", "")).strip()
            self._last_authorized_site_id = site_id_str
            return {
                "authorized": True,
                "reason": "Authorized",
                "server_id": server_id,
                "site_id": site_id_str,
                "site_name": matched_site.get("name", ""),
            }
        except Exception as e:
            logger.error(f"Failed to check server authorization in MongoDB: {e}")
            result["reason"] = f"Authorization lookup error: {e}"
            return result

    def bind_camera_to_site(self, camera_code: str, site_id: str):
        """Binds a camera's current_site to site_id if missing or migrated from another site."""
        if self.db is None or self.collection is None or not camera_code or not site_id:
            return
        try:
            target_site = str(site_id).strip()
            cam = self.collection.find_one({"camera_code": str(camera_code)})
            if not cam:
                return
            old_site = cam.get("current_site")
            old_site_str = str(old_site).strip() if old_site is not None else ""
            if old_site_str == target_site:
                return

            now = datetime.datetime.utcnow()
            self.collection.update_one(
                {"_id": cam["_id"]},
                {"$set": {"current_site": target_site, "updated_at": now}},
            )
            if old_site_str:
                self.db.get_collection("camera_migrations").insert_one({
                    "camera_code": str(camera_code),
                    "from_site": old_site_str,
                    "to_site": target_site,
                    "migrated_at": now,
                    "reason": "Auto-detected on Edge Hub",
                })
                logger.info(f"Logged camera {camera_code} migration from Site #{old_site_str} to Site #{target_site}.")
            else:
                logger.info(f"Bound camera {camera_code} to Site #{target_site}.")
        except Exception as e:
            logger.error(f"Failed to bind camera {camera_code} to site {site_id}: {e}")

    def set_all_streams_offline(self, site_id: Optional[str] = None, camera_codes: Optional[List[str]] = None):
        """Sets camera stream_status to offline for this site's cameras when the agent shuts down cleanly."""
        if self.db is None or self.collection is None:
            return
        try:
            now = datetime.datetime.utcnow()
            effective_site_id = site_id or getattr(self, "_last_authorized_site_id", None)
            target_codes: List[str] = list(camera_codes or [])
            if effective_site_id:
                site_cams = list(self.collection.find({"current_site": str(effective_site_id)}, {"camera_code": 1}))
                for c in site_cams:
                    code = str(c.get("camera_code", "")).strip()
                    if code and code not in target_codes:
                        target_codes.append(code)

            if not target_codes:
                return

            self.collection.update_many(
                {"camera_code": {"$in": target_codes}},
                {"$set": {"stream_status": "offline", "updated_at": now}},
            )
            streams_col = self.db.get_collection("streams")
            streams_col.update_many(
                {"camera_code": {"$in": target_codes}},
                {"$set": {"status": "inactive", "updated_at": now}},
            )
            logger.info(f"Set {len(target_codes)} camera(s) and streams offline in MongoDB.")
        except Exception as e:
            logger.error(f"Failed to set streams offline in MongoDB: {e}")

