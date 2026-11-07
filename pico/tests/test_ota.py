"""
Tests for over-the-air updates: lib/OTA.py (command auth, download, staging),
ota_boot.py (swap / trial / confirm / rollback) and the tools/ota_push.py command format.

Every test runs in an empty temp directory standing in for the Pico's filesystem root.
"""

import hashlib
import hmac
import importlib.util
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

import ota_boot
import lib.OTA as ota_mod
from lib.MQTT import PicoMQTTClient

KEY = "test-key"
TOPIC = "test_topic"


@pytest.fixture(autouse=True)
def fs(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(ota_mod, "OTA_KEY", KEY)
    ota_boot._timer = None
    return tmp_path


def write(path, text):
    ota_boot.makedirs_for(path)
    with open(path, "w") as f:
        f.write(text)


def read(path):
    with open(path) as f:
        return f.read()


def sign(manifest, key=KEY):
    m = json.dumps(manifest)
    return json.dumps({"m": m, "s": hmac.new(key.encode(), m.encode(), hashlib.sha256).hexdigest()})


def manifest_for(files, url="http://127.0.0.1:1/", version="9.9.9", topic=TOPIC):
    return {
        "v": version,
        "t": topic,
        "u": url,
        "f": [[p, hashlib.sha256(d).hexdigest(), len(d)] for p, d in files.items()],
    }


@pytest.fixture
def http_files():
    files = {}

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

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    files["_url"] = "http://127.0.0.1:%d/" % server.server_address[1]
    yield files
    server.shutdown()


@pytest.fixture
def device(monkeypatch):
    restarts = []
    monkeypatch.setattr(ota_mod, "restart", restarts.append)
    mqtt = PicoMQTTClient("aabbccddeeff")
    ota = ota_mod.OTA(mqtt)
    mqtt.connect()
    ota.restarts = restarts
    return mqtt, ota


def statuses(mqtt):
    return [p for t, p in mqtt.client.published if t == ota_mod.STATUS_TOPIC]


# ---------------------------------------------------------------------------
# Command authentication
# ---------------------------------------------------------------------------

def test_hmac_matches_stdlib():
    for key in (b"k", b"x" * 64, b"y" * 100):
        assert ota_mod.hmac_sha256(key, b"msg") == hmac.new(key, b"msg", hashlib.sha256).digest()


def test_parse_command_accepts_signed_manifest():
    m = manifest_for({"lib/A.py": b"a"})
    assert ota_mod.parse_command(sign(m)) == m


@pytest.mark.parametrize("manifest, key, reason", [
    (manifest_for({"lib/A.py": b"a"}), "wrong-key", "bad signature"),
    (manifest_for({"lib/A.py": b"a"}, topic="other"), KEY, "manifest is for"),
    (manifest_for({"lib/A.py": b"a"}, url="https://x/"), KEY, "http://"),
    (manifest_for({"main.py": b"a"}), KEY, "refusing path"),
    (manifest_for({"constants/secrets.py": b"a"}), KEY, "refusing path"),
    (manifest_for({"../evil.py": b"a"}), KEY, "refusing path"),
    (manifest_for({"/lib/A.py": b"a"}), KEY, "refusing path"),
])
def test_parse_command_rejects(manifest, key, reason):
    with pytest.raises(ValueError, match=reason):
        ota_mod.parse_command(sign(manifest, key))


def test_parse_command_requires_key(monkeypatch):
    monkeypatch.setattr(ota_mod, "OTA_KEY", None)
    with pytest.raises(ValueError, match="OTA_KEY"):
        ota_mod.parse_command(sign(manifest_for({"lib/A.py": b"a"})))


# ---------------------------------------------------------------------------
# Boot: swap, trial, confirm, rollback
# ---------------------------------------------------------------------------

def stage(new, old):
    for p, text in old.items():
        write(p, text)
    for p, text in new.items():
        write(ota_boot.NEW_DIR + p, text)
    ota_boot.write_state({
        "phase": "swap", "version": "2", "prev": "1",
        "files": list(new), "added": [p for p in new if p not in old],
    })


def test_boot_without_update_does_nothing_and_cleans_leftovers():
    write("app.py", "app")
    write(ota_boot.NEW_DIR + "lib/A.py", "half downloaded")
    ota_boot.boot()
    assert read("app.py") == "app"
    assert not ota_boot.exists(ota_boot.OTA_DIR)


def test_boot_swaps_then_confirm_clears_backup():
    stage({"app.py": "new app", "lib/B.py": "new file"}, {"app.py": "old app"})
    ota_boot.boot()
    assert read("app.py") == "new app"
    assert read("lib/B.py") == "new file"
    state = ota_boot.read_state()
    assert state["phase"] == "trial" and state["boots"] == 1
    assert ota_boot._timer.active and ota_boot._timer.period == ota_boot.TRIAL_MS

    timer = ota_boot._timer
    assert ota_boot.confirm() == "2"
    assert not timer.active
    assert not ota_boot.exists(ota_boot.OTA_DIR)
    assert read("app.py") == "new app"
    assert ota_boot.confirm() is None


def test_second_boot_without_confirm_rolls_back():
    stage({"app.py": "new app", "lib/B.py": "new file"}, {"app.py": "old app"})
    ota_boot.boot()
    ota_boot.boot()  # crashed / hung / watchdog before confirming
    assert read("app.py") == "old app"
    assert not ota_boot.exists("lib/B.py")
    assert not ota_boot.exists(ota_boot.OTA_DIR)
    assert read(ota_boot.RESULT_FILE).startswith("rolled back OTA 2 failed")
    assert "rolled back to 1" in read(ota_boot.REASON_FILE)


def test_swap_resumes_after_power_cut():
    stage({"app.py": "new app", "lib/A.py": "new a"}, {"app.py": "old app", "lib/A.py": "old a"})
    # Power cut after app.py was backed up but before the new one moved in
    ota_boot._move("app.py", ota_boot.BAK_DIR + "app.py")
    ota_boot.boot()
    assert read("app.py") == "new app"
    assert read("lib/A.py") == "new a"
    ota_boot.boot()
    assert read("app.py") == "old app"
    assert read("lib/A.py") == "old a"


def test_state_survives_power_cut_mid_write():
    ota_boot.write_state({"phase": "trial", "version": "2"})
    os.rename(ota_boot.STATE_FILE, ota_boot.STATE_TMP)
    assert ota_boot.read_state()["version"] == "2"


def test_trial_timer_resets_unconfirmed_version(monkeypatch):
    import machine
    resets = []
    monkeypatch.setattr(machine, "reset", lambda: resets.append(1))
    stage({"app.py": "new"}, {"app.py": "old"})
    ota_boot.boot()
    ota_boot._timer.callback(ota_boot._timer)
    assert resets == [1]


def test_failed_import_during_trial_resets(monkeypatch):
    import machine
    resets = []
    monkeypatch.setattr(machine, "reset", lambda: resets.append(1))
    ota_boot.failed(SyntaxError("x"))
    assert resets == []  # not on trial: leave it in the REPL
    stage({"app.py": "new"}, {"app.py": "old"})
    ota_boot.boot()
    ota_boot.failed(SyntaxError("x"))
    assert resets == [1]


# ---------------------------------------------------------------------------
# Device: MQTT wiring, download, staging
# ---------------------------------------------------------------------------

def test_subscribes_and_announces_update_entity(device):
    mqtt, ota = device
    assert ota_mod.INSTALL_TOPIC.encode() in mqtt.client.subscribed
    mqtt.sync()
    payloads = dict(mqtt.client.published)
    disc = json.loads(payloads[ota_mod.DISCOVERY_TOPIC])
    assert disc["state_topic"] == ota_mod.STATE_TOPIC
    assert disc["latest_version_topic"] == ota_mod.LATEST_TOPIC
    assert disc["device"]["identifiers"]
    state = json.loads(payloads[ota_mod.STATE_TOPIC])
    assert state == {"installed_version": ota_mod.VERSION, "in_progress": False}


def test_install_downloads_verifies_and_stages(device, http_files):
    mqtt, ota = device
    new = {"app.py": b"new app\n" * 500, "lib/New.py": b"x = 1\n"}
    http_files.update(new)
    write("app.py", "old app")

    mqtt._on_message(ota_mod.INSTALL_TOPIC.encode(), sign(manifest_for(new, http_files["_url"])).encode())
    assert ota.pending
    ota.poll()

    assert ota.restarts and "9.9.9" in ota.restarts[0]
    state = ota_boot.read_state()
    assert state["phase"] == "swap"
    assert state["added"] == ["lib/New.py"]
    assert read("app.py") == "old app"  # nothing replaced until the next boot

    ota_boot.boot()
    assert Path("app.py").read_bytes() == new["app.py"]
    assert Path("lib/New.py").read_bytes() == new["lib/New.py"]


def test_install_rejects_tampered_file(device, http_files):
    mqtt, ota = device
    m = manifest_for({"lib/A.py": b"good"}, http_files["_url"])
    http_files["lib/A.py"] = b"evil"
    ota.pending = sign(m).encode()
    ota.poll()
    assert not ota.restarts
    assert statuses(mqtt)[-1] == "failed: lib/A.py failed verification"
    assert not ota_boot.exists(ota_boot.OTA_DIR)
    assert ota.in_progress is False


def test_install_reports_http_errors(device, http_files):
    mqtt, ota = device
    ota.pending = sign(manifest_for({"lib/A.py": b"a"}, http_files["_url"])).encode()
    ota.poll()
    assert statuses(mqtt)[-1].startswith("failed: HTTP 404")


def test_same_version_is_a_no_op(device):
    mqtt, ota = device
    ota.pending = sign(manifest_for({"lib/A.py": b"a"}, version=ota_mod.VERSION)).encode()
    ota.poll()
    assert statuses(mqtt)[-1].startswith("ok %s" % ota_mod.VERSION)


def test_unsigned_command_is_rejected(device):
    mqtt, ota = device
    ota.pending = sign(manifest_for({"lib/A.py": b"a"}), key="nope").encode()
    ota.poll()
    assert statuses(mqtt)[-1] == "rejected: bad signature"


def test_confirm_reports_ok_once_healthy(device):
    mqtt, _ = device
    stage({"app.py": "new"}, {"app.py": "old"})
    ota_boot.boot()
    ota = ota_mod.OTA(mqtt)  # the new version starting up
    ota.confirm()
    assert statuses(mqtt)[-1] == "ok 2"
    ota.confirm()
    assert statuses(mqtt).count("ok 2") == 1


def test_rollback_result_reported_after_reconnect(device):
    mqtt, _ = device
    stage({"app.py": "new"}, {"app.py": "old"})
    ota_boot.boot()
    ota_boot.boot()
    ota = ota_mod.OTA(mqtt)  # the old version starting up again
    mqtt.sync()
    assert statuses(mqtt)[-1].startswith("rolled back")
    assert not ota_boot.exists(ota_boot.RESULT_FILE)


# ---------------------------------------------------------------------------
# tools/ota_push.py produces commands the device accepts
# ---------------------------------------------------------------------------

def _load_push_tool():
    pytest.importorskip("paho.mqtt.client")
    path = Path(__file__).resolve().parents[2] / "tools" / "ota_push.py"
    spec = importlib.util.spec_from_file_location("ota_push", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_push_tool_command_is_accepted_by_device():
    push = _load_push_tool()
    files = push.collect_files()
    assert "app.py" in files and "lib/OTA.py" in files
    assert not set(files) & set(ota_boot.PROTECTED)
    assert not any(p.startswith("tests/") or "secrets" in p for p in files)
    assert set(push.PROTECTED) == set(ota_boot.PROTECTED)

    _, command = push.build_command(files, "9.9.9", TOPIC, "http://10.0.0.5:8765/", KEY)
    manifest = ota_mod.parse_command(command)
    assert {f[0] for f in manifest["f"]} == set(files)
