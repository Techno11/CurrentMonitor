# MicroPython firmware (Raspberry Pi Pico W)

`RPI_PICO_W-20260824-v1.29.0.uf2` — MicroPython v1.29.0 for the Pico W (RP2040 + CYW43 WiFi),
from https://micropython.org/download/RPI_PICO_W/

## Flashing

1. Unplug the Pico W. Hold **BOOTSEL** and plug it into USB, then release. It mounts as a drive named `RPI-RP2`.
2. Copy the `.uf2` onto the `RPI-RP2` drive. The Pico reboots into MicroPython by itself when the copy finishes.
3. Your files (`main.py`, `lib/`, `constants/`, including `secrets.py`) normally survive a firmware update.
   If they're gone, re-upload the `pico/` folder with MicroPico, plus your `constants/secrets.py`.

Note: the watchdog in `main.py` resets the board within about 8 s if the code stops, which can make the REPL hard to use.
BOOTSEL mode is not affected by it.

Kept outside `pico/` so MicroPico's "Upload project" doesn't copy it onto the board.
