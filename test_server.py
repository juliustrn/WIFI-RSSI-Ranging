import json
import threading
import unittest
from unittest.mock import patch
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer

from server import Handler, RangingState
from windows_wifi import AccessPoint


FIRST = AccessPoint("Lab", "02:00:00:00:00:01", -45)
SECOND = AccessPoint("Lab", "02:00:00:00:00:02", -70)
THIRD = AccessPoint("Hall", "02:00:00:00:00:03", -80)


class RangingTests(unittest.TestCase):
    def setUp(self):
        self.state = RangingState(-45, 2.5, False)

    def test_selects_two_strongest_by_bssid_and_estimates_distance(self):
        self.state.record_scan([THIRD, FIRST, SECOND])
        readings = self.state.snapshot()["selected"]
        self.assertEqual([point["ssid"] for point in readings], ["Lab", "Lab"])
        self.assertEqual([point["bssid"] for point in readings], [FIRST.bssid, SECOND.bssid])
        self.assertEqual([point["distance_m"] for point in readings], [1.0, 10.0])

    def test_missing_ap_keeps_its_slot_and_recovers(self):
        self.state.record_scan([FIRST, SECOND, THIRD])
        self.state.record_scan([FIRST, THIRD])
        missing = self.state.snapshot()["selected"][1]
        self.assertEqual(missing["bssid"], SECOND.bssid)
        self.assertIsNone(missing["rssi_dbm"])
        self.assertIsNone(missing["distance_m"])
        self.state.select(THIRD.bssid, SECOND.bssid)
        self.state.record_scan([FIRST, SECOND, THIRD])
        self.assertEqual([THIRD.bssid, SECOND.bssid], [point["bssid"] for point in
                         self.state.snapshot()["selected"]])
        self.assertEqual(self.state.snapshot()["selected"][1]["rssi_dbm"], -70)

    def test_scan_error_removes_readings_and_next_scan_clears_error(self):
        self.state.record_scan([FIRST, SECOND])
        self.state.record_error("Wi-Fi turned off")
        snapshot = self.state.snapshot(include_inventory=True)
        self.assertEqual(snapshot["error"], "Wi-Fi turned off")
        self.assertEqual(len(snapshot["available"]), 2)
        self.assertTrue(all(point["rssi_dbm"] is None for point in snapshot["available"]))
        self.assertTrue(all(point["rssi_dbm"] is None for point in snapshot["selected"]))
        self.state.record_scan([FIRST, SECOND])
        self.assertIsNone(self.state.snapshot()["error"])

    def test_empty_scan_keeps_alternative_selectable_until_recent_list_expires(self):
        with patch("server.time.monotonic", return_value=100) as clock:
            self.state.record_scan([FIRST, SECOND, THIRD])
            clock.return_value = 105
            self.state.record_scan([])
            self.assertEqual(len(self.state.snapshot(include_inventory=True)["available"]), 3)
            self.state.select(THIRD.bssid, SECOND.bssid)
            point = self.state.snapshot()["selected"][0]
            self.assertEqual(point["bssid"], THIRD.bssid)
            self.assertIsNone(point["distance_m"])
            clock.return_value = 161
            self.assertEqual(self.state.snapshot(include_inventory=True)["available"], [])
            self.assertEqual(self.state.snapshot()["selected"][0]["bssid"], THIRD.bssid)
            with self.assertRaises(ValueError):
                self.state.select(FIRST.bssid, SECOND.bssid)

    def test_ap_with_expired_measurement_is_selectable_without_fake_distance(self):
        expired = AccessPoint(THIRD.ssid, THIRD.bssid, None)
        self.state.record_scan([FIRST, expired, SECOND])
        self.state.select(FIRST.bssid, THIRD.bssid)
        point = self.state.snapshot()["selected"][1]
        self.assertIsNone(point["rssi_dbm"])
        self.assertIsNone(point["distance_m"])
        self.state.record_scan([FIRST, THIRD])
        self.assertEqual(self.state.snapshot()["selected"][1]["rssi_dbm"], THIRD.rssi_dbm)

    def test_http_live_reselection_and_invalid_requests(self):
        self.state.record_scan([FIRST, SECOND, THIRD])
        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.state = self.state
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                origin = f"http://127.0.0.1:{server.server_port}"
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
                self.addCleanup(connection.close)

                def request(method, path, pair=None, request_origin=origin):
                    connection.request(method, path, json.dumps(pair) if pair is not None else None,
                                       {"Content-Type": "application/json", "Origin": request_origin})
                    response = connection.getresponse()
                    return response.status, json.load(response)

                self.assertEqual(request("POST", "/api/selection", [FIRST.bssid, FIRST.bssid])[0], 400)
                self.assertEqual(request("POST", "/api/selection", [FIRST.bssid, "missing"])[0], 400)
                self.assertEqual(request("POST", "/api/selection", [THIRD.bssid, FIRST.bssid], "null")[0], 403)
                self.assertEqual(request("POST", "/api/selection", [THIRD.bssid, FIRST.bssid])[0], 200)
                status, data = request("GET", "/api/readings")
                self.assertEqual(status, 200)
                self.assertNotIn("available", data)
                self.assertEqual([point["bssid"] for point in data["selected"]], [THIRD.bssid, FIRST.bssid])
                self.state.record_scan([AccessPoint(THIRD.ssid, THIRD.bssid, -55), FIRST])
                self.assertEqual(request("GET", "/api/readings")[1]["selected"][0]["rssi_dbm"], -55)
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    unittest.main()
