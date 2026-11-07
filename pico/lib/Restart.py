import machine
from time import sleep_ms
from constants.constants import get_debug

d_print = get_debug("Restart")

# Why we last rebooted. On rp2 machine.reset() reports as WDT_RESET, so this file is the only way to
# tell an intentional restart from a real watchdog hang.
REASON_FILE = "last_reset.txt"

# Called (best effort) right before resetting, e.g. to shut the WiFi radio down cleanly
_hooks = []


def on_restart(fn):
    _hooks.append(fn)


def _reset_cause_name():
    try:
        cause = machine.reset_cause()
    except Exception:
        return "unknown"
    for name in ("PWRON_RESET", "HARD_RESET", "WDT_RESET", "DEEPSLEEP_RESET", "SOFT_RESET"):
        if getattr(machine, name, None) == cause:
            return name
    return str(cause)


# Describe why this boot happened, consuming the saved restart reason
def boot_reason():
    saved = None
    try:
        with open(REASON_FILE) as f:
            saved = f.read()
        import os
        os.remove(REASON_FILE)
    except Exception:
        pass
    if saved:
        return "Boot (%s): %s" % (_reset_cause_name(), saved)
    return "Boot (%s)" % _reset_cause_name()


def restart(reason):
    d_print("Restarting: %s", reason)
    try:
        with open(REASON_FILE, "w") as f:
            f.write(reason[:200])
    except Exception:
        pass
    # Give any final MQTT message time to leave
    sleep_ms(1000)
    for fn in _hooks:
        try:
            fn()
        except Exception:
            pass
    machine.reset()
