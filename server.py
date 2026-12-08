"""Scan Wi-Fi and serve the laptop controls and Android measurements."""

import argparse
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
from pathlib import Path
import sys
import threading
import time

import windows_wifi
from windows_wifi import AccessPoint


KEEP_AP_SECONDS = 60


class RangingState:
    def __init__(self, reference_dbm, exponent, demo):
        self.reference_dbm = reference_dbm
        self.exponent = exponent
        self.demo = demo
        self.lock = threading.Lock()
        self.visible = {}
        self.recent = {}
        self.selected = ()
        self.scanned_at_ms = None
        self.error = None

    def record_scan(self, access_points):
        now = time.monotonic()
        measured = sorted((point for point in access_points if point.rssi_dbm is not None),
                          key=lambda point: (-point.rssi_dbm, point.bssid))
        with self.lock:
            self.visible = {point.bssid: point for point in access_points}
            self.recent = {bssid: seen for bssid, seen in self.recent.items()
                           if now - seen[1] < KEEP_AP_SECONDS}
            self.recent.update({point.bssid: (point, now) for point in access_points})
            if not self.selected and len(measured) >= 2:
                self.selected = tuple(measured[:2])
            self.scanned_at_ms = time.time_ns() // 1_000_000
            self.error = None

    def record_error(self, message):
        with self.lock:
            self.visible = {}
            self.error = message

    def select(self, first, second):
        if first == second:
            raise ValueError("Select two different access points.")
        with self.lock:
            # A missing current selection can stay in its slot while the other slot changes.
            known = {point.bssid: point for point in self.selected} | self.recent_choices() | self.visible
            if first not in known or second not in known:
                raise ValueError("An access point is no longer in the recent list. Choose another AP.")
            self.selected = (known[first], known[second])

    def recent_choices(self):
        cutoff = time.monotonic() - KEEP_AP_SECONDS
        return {bssid: point for bssid, (point, seen_at) in self.recent.items() if seen_at > cutoff}

    def snapshot(self, include_inventory=False):
        with self.lock:
            selected = []
            for previous in self.selected:
                current = self.visible.get(previous.bssid)
                point = {"ssid": (current or previous).ssid, "bssid": previous.bssid,
                         "rssi_dbm": None, "distance_m": None}
                if current is not None and current.rssi_dbm is not None:
                    point["rssi_dbm"] = current.rssi_dbm
                    point["distance_m"] = 10 ** ((self.reference_dbm - current.rssi_dbm)
                                                  / (10 * self.exponent))
                selected.append(point)
            result = {"selected": selected, "scanned_at_ms": self.scanned_at_ms,
                      "error": self.error, "demo": self.demo}
            if include_inventory:
                result["available"] = []
                for bssid, point in (self.recent_choices() | self.visible).items():
                    entry = asdict(point)
                    if bssid not in self.visible:
                        entry["rssi_dbm"] = None
                    result["available"].append(entry)
            return result


def demo_scan():
    phase = time.monotonic() / 3
    return [
        AccessPoint("Demo Lab", "02:00:00:00:00:01", -53 + round(5 * math.sin(phase))),
        AccessPoint("Demo Lab", "02:00:00:00:00:02", -63 + round(4 * math.cos(phase))),
        AccessPoint("Demo Hall", "02:00:00:00:00:03", -71 + round(6 * math.sin(phase + 2))),
    ]


def scan_loop(state, stop, interval):
    scan = demo_scan if state.demo else windows_wifi.scan
    while not stop.is_set():
        started = time.monotonic()
        try:
            state.record_scan(scan())
        except OSError as error:
            if state.snapshot()["error"] != str(error):
                print(error, file=sys.stderr, flush=True)
            state.record_error(str(error))
        stop.wait(max(0, interval - (time.monotonic() - started)))


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(4)
        super().setup()

    def respond(self, status, body, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, status, data):
        self.respond(status, json.dumps(data, allow_nan=False).encode(), "application/json")

    def do_GET(self):
        if self.path == "/api/readings":
            self.send_json(200, self.server.state.snapshot())
        elif self.path in ("/", "/api/inventory") and self.client_address[0] == "127.0.0.1":
            if self.path == "/":
                self.respond(200, self.server.dashboard, "text/html; charset=utf-8")
            else:
                self.send_json(200, self.server.state.snapshot(include_inventory=True))
        else:
            self.send_json(404, {"error": "Not found."})

    def do_POST(self):
        if self.path != "/api/selection":
            self.send_json(404, {"error": "Not found."})
            return
        origin = f"http://127.0.0.1:{self.server.server_port}"
        if self.client_address[0] != "127.0.0.1" or self.headers.get("Origin") != origin:
            self.send_json(403, {"error": f"Use the laptop dashboard at {origin}."})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1024 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a small JSON selection.")
            pair = json.loads(self.rfile.read(size))
            if not isinstance(pair, list) or len(pair) != 2 or not all(
                    isinstance(item, str) for item in pair):
                raise ValueError("Provide exactly two access point IDs.")
            self.server.state.select(*pair)
        except (ValueError, TimeoutError) as error:
            self.send_json(400, {"error": str(error)})
        else:
            self.send_json(200, self.server.state.snapshot(include_inventory=True))

    def log_message(self, format, *args):
        pass  # The phone polls frequently. Scan errors are reported by scan_loop.


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--interval", type=float, default=5, help="seconds between scan starts")
    parser.add_argument("--reference-dbm", type=float, default=-45, help="RSSI at one meter")
    parser.add_argument("--exponent", type=float, default=2.5, help="path-loss exponent")
    parser.add_argument("--demo", action="store_true", help="serve simulated RSSI for three APs")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    if not math.isfinite(args.interval) or args.interval < 1:
        parser.error("interval must be a finite number of at least one second")
    if not -127 <= args.reference_dbm < 0 or not 1 <= args.exponent <= 10:
        parser.error("reference RSSI must be in [-127, 0) and exponent must be in [1, 10]")
    if not args.demo and sys.platform != "win32":
        parser.error("live scanning requires Windows. Use --demo for simulated data.")

    state = RangingState(args.reference_dbm, args.exponent, args.demo)
    stop = threading.Event()
    try:
        with ThreadingHTTPServer(("0.0.0.0", args.port), Handler) as server:
            server.state = state
            server.dashboard = Path(__file__).with_name("dashboard.html").read_bytes()
            worker = threading.Thread(target=scan_loop, args=(state, stop, args.interval), daemon=True)
            worker.start()
            print(f"Laptop dashboard: http://127.0.0.1:{args.port}/", flush=True)
            print(f"Android server: the laptop's Wi-Fi IPv4 address with port {args.port}.", flush=True)
            try:
                server.serve_forever()
            finally:
                stop.set()
    except KeyboardInterrupt:
        pass
    except OSError as error:
        parser.exit(1, f"Server could not start on port {args.port}: {error}\n")


if __name__ == "__main__":
    main()
