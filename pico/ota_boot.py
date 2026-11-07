# OTA boot logic: finishes a staged update, rolls back a failed one, and confirms a good one.
# Like main.py this file is never replaced over the air (a bug here can't be undone remotely),
# so keep it small and change it only over USB.
#
# Update lifecycle (lib/OTA.py stages, this file does the rest):
#   staged -> "swap"  : new files verified in _ota/new/, device restarts
#   boot   -> "trial" : old files moved to _ota/bak/, new ones put in place
#   trial boot #1     : app runs; confirm() once healthy deletes the backup
#   trial boot #2     : the new version never confirmed (crash, hang, watchdog) -> roll back
import os
import json

OTA_DIR = "_ota"
NEW_DIR = OTA_DIR + "/new/"
BAK_DIR = OTA_DIR + "/bak/"
STATE_FILE = OTA_DIR + "/state.json"
STATE_TMP = OTA_DIR + "/state.tmp"
# Outcome of the last update for the app to report once MQTT is up
RESULT_FILE = "ota_result.txt"
# Shared with lib/Restart.py so the boot log explains a rollback
REASON_FILE = "last_reset.txt"

# Never shipped over the air
PROTECTED = ("main.py", "ota_boot.py", "constants/secrets.py")

# A trial version that hasn't confirmed by now is reset (and then rolled back)
TRIAL_MS = 10 * 60 * 1000

_timer = None


def exists(path):
    try:
        os.stat(path)
        return True
    except OSError:
        return False


def _is_dir(path):
    return os.stat(path)[0] & 0x4000 != 0


def makedirs_for(path):
    # Create every parent directory of a file path
    parts = path.split("/")[:-1]
    cur = ""
    for part in parts:
        cur = cur + "/" + part if cur else part
        if not exists(cur):
            os.mkdir(cur)


def rmtree(path):
    if not exists(path):
        return
    if _is_dir(path):
        for name in os.listdir(path):
            rmtree(path + "/" + name)
        os.rmdir(path)
    else:
        os.remove(path)


def _move(src, dst):
    if exists(dst):
        os.remove(dst)
    makedirs_for(dst)
    os.rename(src, dst)


def read_state():
    # STATE_TMP only survives on its own if we lost power mid write_state()
    for path in (STATE_FILE, STATE_TMP):
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            pass
    return None


def write_state(state):
    makedirs_for(STATE_TMP)
    with open(STATE_TMP, "w") as f:
        json.dump(state, f)
    if exists(STATE_FILE):
        os.remove(STATE_FILE)
    os.rename(STATE_TMP, STATE_FILE)


def _write(path, text):
    try:
        with open(path, "w") as f:
            f.write(text)
    except OSError:
        pass


# Put staged files in place, backing up the originals. Safe to re-run after a power cut.
def swap(state):
    for path in state["files"]:
        staged = NEW_DIR + path
        if not exists(staged):
            continue  # already moved on a previous attempt
        bak = BAK_DIR + path
        if exists(path):
            if exists(bak):
                os.remove(path)  # backup taken on a previous attempt
            else:
                _move(path, bak)
        _move(staged, path)
    rmtree(NEW_DIR[:-1])
    state["phase"] = "trial"
    state["boots"] = 0
    write_state(state)


# Restore the backed-up files and remove ones the update added. Safe to re-run.
def rollback(state, why):
    for path in state["files"]:
        bak = BAK_DIR + path
        if exists(bak):
            _move(bak, path)
        elif path in state.get("added", ()) and exists(path):
            os.remove(path)
    rmtree(OTA_DIR)
    msg = "OTA %s failed (%s), rolled back to %s" % (state.get("version"), why, state.get("prev"))
    _write(RESULT_FILE, "rolled back " + msg)
    _write(REASON_FILE, msg)


# Called by the app once the new version is healthy. Returns the confirmed version, or None.
def confirm():
    global _timer
    state = read_state()
    if not state or state.get("phase") != "trial":
        return None
    if _timer is not None:
        _timer.deinit()
        _timer = None
    rmtree(OTA_DIR)
    return state.get("version")


def _expire(_t):
    state = read_state()
    if state and state.get("phase") == "trial":
        import machine
        _write(REASON_FILE, "OTA %s did not confirm in time" % state.get("version"))
        machine.reset()


def _arm_timer():
    global _timer
    try:
        from machine import Timer
        _timer = Timer(mode=Timer.ONE_SHOT, period=TRIAL_MS, callback=_expire)
    except Exception as e:
        print("OTA: trial timer unavailable:", e)


# Run from main.py before the app is imported
def boot():
    state = read_state()
    if state is None:
        # Leftovers from an interrupted download
        if exists(OTA_DIR):
            rmtree(OTA_DIR)
        return
    phase = state.get("phase")
    if phase == "swap":
        swap(state)
    elif phase != "trial":
        rmtree(OTA_DIR)
        return
    if state.get("boots", 0) >= 1:
        rollback(state, "rebooted before confirming")
        return
    state["boots"] = state.get("boots", 0) + 1
    write_state(state)
    _arm_timer()


# Called by main.py when the app fails to import. Mid-trial that means roll back now.
def failed(e):
    state = read_state()
    if state and state.get("phase") == "trial":
        import machine
        _write(REASON_FILE, "OTA %s failed to start: %r" % (state.get("version"), e))
        machine.reset()
