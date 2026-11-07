"""
Push the current pico/ application to the device over the air.

    python tools/ota_push.py            # serve files, send signed install command, wait for result
    python tools/ota_push.py --dry-run  # just print the manifest

Reads broker settings and OTA_KEY from pico/constants/secrets.py and the version from
pico/constants/constants.py (bump VERSION for every push). Serves the files from this PC over
HTTP, so the Pico must be able to reach this machine (allow Python through the firewall).

Exit codes: 0 installed and confirmed, 1 rejected/failed/rolled back, 2 timed out.
"""
import argparse
import hashlib
import hmac
import json
import re
import runpy
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import paho.mqtt.client as paho

PICO = Path(__file__).resolve().parent.parent / "pico"
# Must match ota_boot.PROTECTED: never shipped over the air
PROTECTED = {"main.py", "ota_boot.py", "constants/secrets.py"}


def collect_files():
    paths = ["app.py"]
    for folder in ("lib", "constants"):
        for p in sorted((PICO / folder).rglob("*.py")):
            rel = p.relative_to(PICO).as_posix()
            if "__pycache__" in rel or Path(rel).name.startswith("secrets"):
                continue
            paths.append(rel)
    return {rel: (PICO / rel).read_bytes() for rel in paths if rel not in PROTECTED}


def read_version():
    text = (PICO / "constants" / "constants.py").read_text(encoding="utf-8")
    return re.search(r'^VERSION\s*=\s*"([^"]+)"', text, re.M).group(1)


def local_ip_towards(host):
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect((host, 1883))
        return s.getsockname()[0]


def build_command(files, version, topic, base_url, key):
    manifest = json.dumps({
        "v": version,
        "t": topic,
        "u": base_url,
        "f": [[path, hashlib.sha256(data).hexdigest(), len(data)] for path, data in files.items()],
    }, separators=(",", ":"))
    sig = hmac.new(key.encode(), manifest.encode(), hashlib.sha256).hexdigest()
    return manifest, json.dumps({"m": manifest, "s": sig}, separators=(",", ":"))


def serve(files, port):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            data = files.get(self.path.lstrip("/"))
            if data is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, fmt, *args):
            print("  http:", self.client_address[0], fmt % args)

    class Server(ThreadingHTTPServer):
        # On Windows SO_REUSEADDR lets a second process share the port and steal requests
        allow_reuse_address = sys.platform != "win32"

    server = Server(("0.0.0.0", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def make_client(client_id):
    try:
        return paho.Client(paho.CallbackAPIVersion.VERSION1, client_id=client_id)
    except AttributeError:  # paho-mqtt < 2.0
        return paho.Client(client_id=client_id)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--secrets", default=str(PICO / "constants" / "secrets.py"))
    ap.add_argument("--host", help="IP the Pico should download from (default: auto-detect)")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--timeout", type=int, default=900, help="seconds to wait for the device to confirm")
    ap.add_argument("--force", action="store_true", help="push even if the device reports this version")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not Path(args.secrets).exists():
        sys.exit("%s not found: copy the device's secrets.py there (see secrets.example.py)" % args.secrets)
    secrets = runpy.run_path(args.secrets)
    key = secrets.get("OTA_KEY")
    mq = secrets["MQTT"]
    if not key:
        sys.exit("OTA_KEY is not set in %s" % args.secrets)
    topic = mq["topic"]
    version = read_version()
    files = collect_files()
    host = args.host or local_ip_towards(mq["server_ip"])
    base_url = "http://%s:%d/" % (host, args.port)
    manifest, command = build_command(files, version, topic, base_url, key)

    print("Version %s, %d files, %d bytes, served from %s" % (
        version, len(files), sum(len(d) for d in files.values()), base_url))
    if args.dry_run:
        print(json.dumps(json.loads(manifest), indent=2))
        return 0

    status_topic = topic + "/ota/status"
    state_topic = topic + "/ota/state"
    events = []
    installed = {}
    lock = threading.Condition()

    def on_message(_c, _u, msg):
        with lock:
            if msg.topic == state_topic:
                try:
                    installed["v"] = json.loads(msg.payload).get("installed_version")
                except ValueError:
                    pass
            else:
                events.append(msg.payload.decode(errors="replace"))
            lock.notify_all()

    client = make_client("ota_push_%d" % int(time.time()))
    client.username_pw_set(mq["username"], mq["password"])
    client.on_message = on_message
    client.connect(mq["server_ip"], 1883, keepalive=60)
    client.subscribe([(status_topic, 0), (state_topic, 0)])
    client.loop_start()

    # Retained state tells us what the device is running
    with lock:
        lock.wait_for(lambda: "v" in installed, timeout=3)
    current = installed.get("v")
    print("Device reports version %s" % (current or "unknown (no OTA state published yet)"))
    if current == version and not args.force:
        client.loop_stop()
        sys.exit("Device already runs %s; bump VERSION in pico/constants/constants.py (or use --force)" % version)

    server = serve(files, args.port)
    # Lets Home Assistant's update entity show the new version as available
    client.publish(topic + "/ota/latest", version, retain=True)
    client.publish(topic + "/ota/install", command)
    print("Install command sent, waiting for the device...")

    deadline = time.time() + args.timeout
    heard = False
    code = 2
    try:
        while time.time() < deadline:
            with lock:
                lock.wait_for(lambda: events, timeout=1)
                batch, events[:] = list(events), []
            for line in batch:
                heard = True
                print("  device:", line)
                if line.startswith("ok "):
                    code = 0
                elif line.startswith(("rejected", "failed", "rolled back")):
                    code = 1
            if code != 2:
                break
            if not heard and time.time() > deadline - args.timeout + 30:
                print("  (no response after 30 s; is the device online and running an OTA-capable version?)")
                heard = True
    finally:
        server.shutdown()
        client.loop_stop()
        client.disconnect()
    if code == 2:
        print("Timed out waiting for the device")
    return code


if __name__ == "__main__":
    sys.exit(main())
