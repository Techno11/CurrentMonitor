
# Enable Debugging
DEBUG = False

# Software Version
VERSION = "0.1.4"

############################ Current measurement ############################
# Current transformer: YHDC SCT-013-000, 100 A : 50 mA (current output, needs an external burden)
CT_TURNS = 2000

# Burden resistor across each CT (tip to sleeve, before the mux), in ohms.
# 22 Ω with ADS_GAIN = 2 covers the full 100 A range (1.56 V peak).
BURDEN_OHMS = 22.0

# ADS1115 full-scale range index: 0=±6.144V 1=±4.096V 2=±2.048V 3=±1.024V 4=±0.512V 5=±0.256V
# Peak burden voltage (amps × 1.414 / CT_TURNS × BURDEN_OHMS) must stay inside it.
ADS_GAIN = 2

# ADS1115 data rate index: 0=8 1=16 2=32 3=64 4=128 5=250 6=475 7=860 samples/s.
# Stay well clear of 128 SPS: sampling near 2× mains frequency makes the RMS swing by up to ~90%.
ADS_RATE = 7

# Sampling window per channel. 500 ms is a whole number of mains cycles at both 50 and 60 Hz.
SAMPLE_WINDOW_MS = 500

# RMS current an idle channel reads (ADC + pickup noise). Removed in quadrature, so channels at
# the noise floor read 0 while real loads are barely affected. Measure on an unloaded channel.
NOISE_FLOOR_A = 0.05

# Calibration trim against a reference clamp meter: gain = meter_amps / reported_amps.
# CAL_GAIN applies to every channel; CHANNEL_CAL_GAIN overrides per channel, e.g. {(0, 3): 1.02}
# 2026-12-03: 75 W incandescent on #3-5 read 0.585 A on a clamp vs 0.309 A reported. The CTs turned
# out to have a built-in burden (~20 Ω), so the added 22 Ω resistors roughly halved the signal.
# Set back to 1.0 if the 22 Ω resistors are removed.
CAL_GAIN = 1.89
CHANNEL_CAL_GAIN = {}

############################ Power ############################
# Line voltage, used until a live reading arrives and whenever the live reading goes stale
AC_VOLTS = 123

# Live voltage: a Home Assistant automation publishes a smart plug's voltage (retained) to
# <MQTT topic>/voltage. Readings older than VOLTAGE_STALE_S or outside VOLTAGE_RANGE are ignored.
VOLTAGE_STALE_S = 300
VOLTAGE_RANGE = (90.0, 140.0)

# Without voltage sensing, amps × volts is apparent power (VA); it equals real power only for
# resistive loads. POWER_FACTOR scales it to an estimated real power in W.
POWER_FACTOR = 1.0

# Report VA (Home Assistant "apparent_power") instead of W. Changing this changes the HA unit,
# which HA will ask you to resolve for existing long-term statistics.
APPARENT_POWER = False

# Restart if we've been continuously unhealthy (no WiFi, no broker, I2C errors...) for this long.
# Long enough to ride out a router / Home Assistant reboot after a power outage without boot-looping.
UNHEALTHY_RESET_S = 180

# Scheduled restart interval
DAILY_RESET_S = 86400

# Get a debug function to call from each module.
# Formatting is deferred (d_print("x=%s", x)) so nothing is built on the heap when DEBUG is off.
def get_debug(module):
    def _print(msg, *args):
        if DEBUG:
            print(module, "|", msg % args if args else msg)
    return _print
