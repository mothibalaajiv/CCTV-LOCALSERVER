import unittest
import sys
import os

# Add parent directory to sys.path
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from local_agent.db.mongo_client import normalize_mac, get_mac_suffix, MongoService

class TestMACSuffixMatching(unittest.TestCase):
    def test_normalize_mac(self):
        # Canonical lowercase with colons
        self.assertEqual(normalize_mac("8e:86:dd:f6:d3:86"), "8e:86:dd:f6:d3:86")
        # Uppercase
        self.assertEqual(normalize_mac("8E:86:DD:F6:D3:86"), "8e:86:dd:f6:d3:86")
        # Hyphens
        self.assertEqual(normalize_mac("8e-86-dd-f6-d3-86"), "8e:86:dd:f6:d3:86")
        # Mixed hyphens, colons, spaces, tabs
        self.assertEqual(normalize_mac(" \t8E-86:dd-F6:d3-86 \n"), "8e:86:dd:f6:d3:86")
        # Raw hex string without separators
        self.assertEqual(normalize_mac("8e86ddf6d386"), "8e:86:dd:f6:d3:86")
        # Invalid cases
        self.assertIsNone(normalize_mac("invalid_mac"))
        self.assertIsNone(normalize_mac("8e:86:dd:f6:d3"))      # only 5 octets
        self.assertIsNone(normalize_mac("8e:86:dd:f6:d3:86:99")) # 7 octets
        self.assertIsNone(normalize_mac(""))
        self.assertIsNone(normalize_mac(None))

    def test_get_mac_suffix(self):
        self.assertEqual(get_mac_suffix("8e:86:dd:f6:d3:86"), "f6:d3:86")
        self.assertEqual(get_mac_suffix("6e:4c:bc:f6:d3:86"), "f6:d3:86")
        self.assertEqual(get_mac_suffix("6E-4C-BC-CD-8B-EA"), "cd:8b:ea")
        self.assertEqual(get_mac_suffix("8e:86:dd:cd:8b:ea"), "cd:8b:ea")
        self.assertIsNone(get_mac_suffix("invalid"))

    def test_in_memory_lookup_order_and_fallback(self):
        service = MongoService.__new__(MongoService)
        service.client = None
        service.db = None
        service.collection = None
        service.pending_collection = None
        service._cache = {}
        service._pending_records = []

        # Mock recording pending discoveries
        def mock_record_pending(discovered_mac, suffix=None, ip_address=None, status="pending", candidate_codes=None, reason=""):
            service._pending_records.append({
                "discovered_mac": discovered_mac,
                "suffix": suffix,
                "ip_address": ip_address,
                "status": status,
                "candidate_codes": candidate_codes,
                "reason": reason
            })
        service._record_pending_discovery = mock_record_pending

        # Setup 2 registered cameras in memory
        # Camera 1: 100001, registered: 8e:86:dd:f6:d3:86, location: KEC SECURITY GATE
        # Camera 2: 100002, registered: 6e:4c:bc:cd:8b:ea, location: IT PARK
        service._registered_cameras = [
            {
                "_id": "6adabd398059dd9fc26c5cba",
                "camera_code": "100001",
                "location_name": "KEC SECURITY GATE",
                "registered_mac": "8e:86:dd:f6:d3:86",
                "mac_aliases": []
            },
            {
                "_id": "6adabd448059dd9fc26c5cbb",
                "camera_code": "100002",
                "location_name": "IT PARK",
                "registered_mac": "6e:4c:bc:cd:8b:ea",
                "mac_aliases": []
            }
        ]
        # Populate initial cache
        for c in service._registered_cameras:
            service._cache[c["registered_mac"]] = c
            service._cache[c["registered_mac"].replace(":", "")] = c

        # 1. Exact match test
        info = service.get_camera_db_info("8E:86:DD:F6:D3:86")
        self.assertIsNotNone(info)
        self.assertEqual(info["camera_code"], "100001")
        self.assertEqual(info["location_name"], "KEC SECURITY GATE")
        self.assertEqual(info["matched_via"], "exact")

        # 2. Suffix fallback match test for Camera 1 (discovered with different prefix 6e:4c:bc)
        # Discovered: 6e:4c:bc:f6:d3:86 -> Suffix: f6:d3:86 -> Matches Camera 100001
        info_suffix1 = service.get_camera_db_info("6e:4c:bc:f6:d3:86", ip_address="192.168.1.6")
        self.assertIsNotNone(info_suffix1)
        self.assertEqual(info_suffix1["camera_code"], "100001")
        self.assertEqual(info_suffix1["location_name"], "KEC SECURITY GATE")
        self.assertEqual(info_suffix1["registered_mac"], "8e:86:dd:f6:d3:86")
        self.assertEqual(info_suffix1["matched_via"], "suffix_fallback")

        # 3. Verify alias was cached so next lookup is an alias match
        info_alias = service.get_camera_db_info("6e:4c:bc:f6:d3:86")
        self.assertIsNotNone(info_alias)
        self.assertEqual(info_alias["camera_code"], "100001")
        self.assertEqual(info_alias["matched_via"], "alias")

        # 4. Suffix fallback match test for Camera 2 (discovered with different prefix 8e:86:dd)
        # Discovered: 8e:86:dd:cd:8b:ea -> Suffix: cd:8b:ea -> Matches Camera 100002
        info_suffix2 = service.get_camera_db_info("8e:86:dd:cd:8b:ea", ip_address="192.168.1.8")
        self.assertIsNotNone(info_suffix2)
        self.assertEqual(info_suffix2["camera_code"], "100002")
        self.assertEqual(info_suffix2["location_name"], "IT PARK")
        self.assertEqual(info_suffix2["registered_mac"], "6e:4c:bc:cd:8b:ea")
        self.assertEqual(info_suffix2["matched_via"], "suffix_fallback")

        # 5. Ambiguous suffix match test:
        # Add another camera sharing suffix "aa:bb:cc"
        service._registered_cameras.append({
            "_id": "cam_ambig_1",
            "camera_code": "200001",
            "location_name": "GATE 1",
            "registered_mac": "11:22:33:aa:bb:cc",
            "mac_aliases": []
        })
        service._registered_cameras.append({
            "_id": "cam_ambig_2",
            "camera_code": "200002",
            "location_name": "GATE 2",
            "registered_mac": "44:55:66:aa:bb:cc",
            "mac_aliases": []
        })
        # Discovered device shares suffix aa:bb:cc with two cameras
        info_ambig = service.get_camera_db_info("99:88:77:aa:bb:cc")
        self.assertIsNone(info_ambig)
        # Check that it recorded an ambiguous pending discovery
        last_pending = service._pending_records[-1]
        self.assertEqual(last_pending["status"], "ambiguous")
        self.assertEqual(last_pending["candidate_codes"], ["200001", "200002"])

        # 6. Unresolved match test (no cameras match suffix):
        info_none = service.get_camera_db_info("12:34:56:78:90:ab")
        self.assertIsNone(info_none)
        last_pending = service._pending_records[-1]
        self.assertEqual(last_pending["status"], "pending")
        self.assertEqual(last_pending["suffix"], "78:90:ab")

if __name__ == "__main__":
    unittest.main()
