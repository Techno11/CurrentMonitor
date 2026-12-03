from constants.constants import get_debug, DAILY_RESET_S
from lib.Heartbeat import Heartbeat
from lib.Restart import restart, boot_reason, on_restart
from time import ticks_ms, ticks_diff, sleep_ms
import gc

d_print = get_debug("Main")

# Heartbeat flashes the onboard LED to signal that we're alive and we'ven't crashed, also feeds watchdog
hb = Heartbeat()
hb.hb()


def main():
    from lib.HealthManager import HealthManager
    from lib.CurrentReader import CurrentReader
    from lib.Wifi import PicoWifi
    from lib.MQTT import PicoMQTTClient
    from lib.OTA import OTA
    from lib.Voltage import Voltage

    boot_msg = boot_reason()

    # Works with the Analog Muxer to read the current from our 16 inputs
    reader = CurrentReader(tick=hb.hb)
    boot_msg += "; ADS found: %s" % reader.get_active()
    d_print(boot_msg)

    # Setup Wifi (pass hb.hb so the watchdog is fed during long connect waits).
    # Connecting happens in the main loop, so a missing AP/router is handled like any other outage.
    wifi = PicoWifi(tick=hb.hb)
    on_restart(wifi.deinit)

    # Setup MQTT; discovery is sent on every (re)connect and whenever Home Assistant restarts
    mqtt = PicoMQTTClient(wifi.get_mac(), reader.get_active(), tick=hb.hb)
    mqtt.queue_log(boot_msg)

    # Over-the-air updates: listens for install commands, confirms a new version once healthy
    ota = OTA(mqtt, tick=hb.hb)

    # Live mains voltage from Home Assistant (falls back to AC_VOLTS)
    voltage = Voltage(mqtt)

    health_manager = HealthManager(mqtt)

    # Startup Time
    start_time = ticks_ms()

    # Main loop
    while True:
        # Do Heartbeat, feed watchdog
        hb.hb()

        # If uptime is greater than 24 hours, restart
        if ticks_diff(ticks_ms(), start_time) > DAILY_RESET_S * 1000:
            try:
                mqtt.publish_log("Scheduled daily restart")
            except Exception:
                pass
            restart("Scheduled daily restart")

        try:
            # Ensure we're connected; an old MQTT socket is dead after WiFi re-associates
            if wifi.ensure_connected():
                mqtt.drop("WiFi reconnected")

            # Reconnect / resync / keepalive
            mqtt.loop()

            # Install an update if one was requested (restarts on success)
            ota.poll()

            if not reader.get_active():
                raise RuntimeError("No ADS1115 detected on I2C bus")

            # Read and publish current
            voltage.poll()
            volts = voltage.get()
            for reading in reader.read_next():
                mqtt.publish_current(reading["device"], reading["pin"], reading["current"], volts)

            # Send healthy message if we've recovered, and we've made it here
            health_manager.is_healthy()
            ota.confirm()
        except Exception as e:
            # Log it; HealthManager restarts if this persists for UNHEALTHY_RESET_S
            health_manager.is_unhealthy(str(e) or repr(e))
            hb.hb()
            sleep_ms(1000)

        gc.collect()


try:
    main()
except Exception as e:
    # Anything escaping main() is unexpected: record it and reboot instead of sitting in the REPL
    restart("Fatal error: %r" % (e,))
