# Over-the-air updates

`ota_push.py` installs the current `pico/` app (everything except `main.py`, `ota_boot.py` and
`constants/secrets.py`) onto the device over WiFi. MicroPython firmware (`.uf2`) updates still need USB.

## One-time setup (over USB)

1. Generate a key: `python -c "import secrets; print(secrets.token_hex(32))"`
2. Put it in `pico/constants/secrets.py` as `OTA_KEY="..."`. Keep that file on this PC too (it's gitignored);
   the push tool reads the broker login and key from it.
3. Upload the whole `pico/` folder with MicroPico as usual.

## Pushing an update

1. Bump `VERSION` in `pico/constants/constants.py`.
2. `pip install paho-mqtt` (once), then `python tools/ota_push.py`
   (`--dry-run` lists what would be sent; `--host` overrides the IP the Pico downloads from).
3. The tool serves the files on port 8765 (allow Python through Windows Firewall), sends a signed
   command to `<topic>/ota/install`, and prints the device's progress until it reports `ok <version>`.

## Safety net

- Files are downloaded to `_ota/new/` and checked against the signed sha256 list before anything changes.
- On the next boot `ota_boot.py` swaps them in, keeping the old files in `_ota/bak/`.
- The new version must reach "Healthy" (WiFi + MQTT + readings) before its next reboot and within 10 minutes,
  or the old files are restored automatically. The result shows up in the Home Assistant log entity and
  the "Firmware" update entity shows the installed version.
- `main.py` and `ota_boot.py` are never updated remotely so a bad push can't break the rollback itself.
