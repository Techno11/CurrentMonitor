# Over-the-air updates of the application files (not the MicroPython firmware).
#
# tools/ota_push.py serves the files over HTTP and publishes a signed command to INSTALL_TOPIC:
#   {"m": "<manifest JSON>", "s": "<hex HMAC-SHA256 of m using OTA_KEY>"}
#   manifest: {"v": version, "t": MQTT topic of the target device, "u": base URL, "f": [[path, sha256, size], ...]}
# Each file is downloaded into _ota/new/ and verified, then ota_boot.py swaps it in on the next boot
# and rolls it back if the new version doesn't reach healthy.
import json
import socket
import hashlib
import gc
from ubinascii import hexlify
import ota_boot
from constants.constants import get_debug, VERSION
from constants.secrets import MQTT
from lib.Restart import restart

try:
    from constants.secrets import OTA_KEY
except ImportError:
    OTA_KEY = None

d_print = get_debug("OTA")

INSTALL_TOPIC = f"{MQTT['topic']}/ota/install"
STATUS_TOPIC = f"{MQTT['topic']}/ota/status"
STATE_TOPIC = f"{MQTT['topic']}/ota/state"
LATEST_TOPIC = f"{MQTT['topic']}/ota/latest"
DISCOVERY_TOPIC = f"homeassistant/update/{MQTT['topic']}_firmware/config"

# Per-operation socket timeout; must stay well under the 8.4 s watchdog
SOCKET_TIMEOUT_S = 3
CHUNK = 1024


def _sha256_hex(data):
    return hexlify(hashlib.sha256(data).digest()).decode()


def hmac_sha256(key, msg):
    if len(key) > 64:
        key = hashlib.sha256(key).digest()
    key = key + b"\x00" * (64 - len(key))
    inner = hashlib.sha256(bytes(b ^ 0x36 for b in key))
    inner.update(msg)
    outer = hashlib.sha256(bytes(b ^ 0x5C for b in key))
    outer.update(inner.digest())
    return outer.digest()


def _same(a, b):
    if len(a) != len(b):
        return False
    diff = 0
    for x, y in zip(a, b):
        diff |= x ^ y
    return diff == 0


def _valid_path(path):
    return (
        isinstance(path, str)
        and path.endswith(".py")
        and not path.startswith("/")
        and ".." not in path.split("/")
        and path not in ota_boot.PROTECTED
        and not path.startswith(ota_boot.OTA_DIR)
    )


# Parse and authenticate an install command. Raises ValueError with the reason.
def parse_command(raw, key=None):
    key = key if key is not None else OTA_KEY
    if not key:
        raise ValueError("OTA_KEY not set in secrets.py")
    cmd = json.loads(raw)
    m = cmd["m"]
    sig = cmd["s"]
    expected = hexlify(hmac_sha256(key.encode(), m.encode())).decode()
    if not _same(expected.encode(), sig.encode()):
        raise ValueError("bad signature")
    manifest = json.loads(m)
    if manifest.get("t") != MQTT["topic"]:
        raise ValueError("manifest is for %s" % manifest.get("t"))
    if not manifest["u"].startswith("http://"):
        raise ValueError("only http:// is supported")
    for entry in manifest["f"]:
        if not _valid_path(entry[0]):
            raise ValueError("refusing path %s" % entry[0])
    return manifest


# Stream an HTTP GET into a file, returning (sha256 hex, bytes written)
def http_download(url, dest, tick=lambda: None):
    hostport, path = (url[len("http://"):].split("/", 1) + [""])[:2]
    host, port = (hostport.split(":", 1) + ["80"])[:2]
    addr = socket.getaddrinfo(host, int(port))[0][-1]
    s = socket.socket()
    try:
        s.settimeout(SOCKET_TIMEOUT_S)
        s.connect(addr)
        s.send(("GET /%s HTTP/1.0\r\nHost: %s\r\n\r\n" % (path, hostport)).encode())
        f = s.makefile("rb")
        status = f.readline().split()
        if len(status) < 2 or status[1] != b"200":
            raise OSError("HTTP %s for %s" % (b" ".join(status[1:]).decode(), path))
        while f.readline() not in (b"\r\n", b"\n", b""):
            pass
        h = hashlib.sha256()
        size = 0
        ota_boot.makedirs_for(dest)
        with open(dest, "wb") as out:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                h.update(chunk)
                out.write(chunk)
                size += len(chunk)
                tick()
        return hexlify(h.digest()).decode(), size
    finally:
        s.close()


class OTA:

    def __init__(self, mqtt, tick=None):
        self.mqtt = mqtt
        self._tick = tick or (lambda: None)
        self.pending = None
        self.in_progress = False
        self.percent = None
        self.result = None
        # Only an update on trial needs confirming
        self._trial = ota_boot.read_state() is not None
        try:
            with open(ota_boot.RESULT_FILE) as f:
                self.result = f.read()
            import os
            os.remove(ota_boot.RESULT_FILE)
        except OSError:
            pass
        mqtt.on_message(INSTALL_TOPIC, self._on_install)
        mqtt.on_sync(self._sync)

    # MQTT callback: just remember it, the main loop installs via poll()
    def _on_install(self, msg):
        self.pending = msg

    def _sync(self):
        self.mqtt.publish(DISCOVERY_TOPIC, json.dumps({
            "name": "Firmware",
            "unique_id": f"{MQTT['topic']}_firmware",
            "state_topic": STATE_TOPIC,
            "latest_version_topic": LATEST_TOPIC,
            "entity_category": "diagnostic",
            "availability_topic": f"{MQTT['topic']}/availability",
            "device": self.mqtt.discovery_device(),
        }), retain=True)
        self.publish_state()
        if self.result:
            self.status(self.result)
            self.result = None

    def publish_state(self):
        state = {"installed_version": VERSION, "in_progress": self.in_progress}
        if self.percent is not None:
            state["update_percentage"] = self.percent
        self.mqtt.publish(STATE_TOPIC, json.dumps(state), retain=True)

    # Report to the push tool and the HA log entity; never raises
    def status(self, text):
        d_print(text)
        try:
            self.mqtt.publish(STATUS_TOPIC, text)
        except Exception:
            pass
        try:
            self.mqtt.publish_log("OTA " + text)
        except Exception:
            pass

    # Call once the app is healthy; confirms an update that is on trial
    def confirm(self):
        if not self._trial:
            return
        self._trial = False
        version = ota_boot.confirm()
        if version:
            self.status("ok %s" % version)

    # Call every main-loop iteration
    def poll(self):
        if self.pending is None:
            return
        raw, self.pending = self.pending, None
        try:
            manifest = parse_command(raw)
        except Exception as e:
            self.status("rejected: %s" % e)
            return
        if manifest["v"] == VERSION:
            self.status("ok %s (already installed)" % VERSION)
            return
        try:
            self.install(manifest)
        except Exception as e:
            ota_boot.rmtree(ota_boot.OTA_DIR)
            self.in_progress = False
            self.percent = None
            try:
                self.publish_state()
            except Exception:
                pass
            self.status("failed: %s" % (str(e) or repr(e)))

    def install(self, manifest):
        version = manifest["v"]
        files = manifest["f"]
        self.status("downloading %s (%d files)" % (version, len(files)))
        self.in_progress = True
        ota_boot.rmtree(ota_boot.OTA_DIR)
        for i, (path, sha, size) in enumerate(files):
            self.percent = i * 100 // len(files)
            self.publish_state()
            got_sha, got_size = http_download(manifest["u"] + path, ota_boot.NEW_DIR + path, self._tick)
            if got_size != size or got_sha != sha:
                raise ValueError("%s failed verification" % path)
            self._tick()
            gc.collect()
        paths = [f[0] for f in files]
        ota_boot.write_state({
            "phase": "swap",
            "version": version,
            "prev": VERSION,
            "files": paths,
            "added": [p for p in paths if not ota_boot.exists(p)],
        })
        self.percent = 100
        self.publish_state()
        self.status("staged %s, restarting" % version)
        restart("OTA update %s -> %s" % (VERSION, version))
