# Boot loader. Never updated over the air; the application lives in app.py.
try:
    import ota_boot
    ota_boot.boot()
except Exception as e:
    ota_boot = None
    print("ota_boot failed:", e)

try:
    import app
except Exception as e:
    if ota_boot:
        ota_boot.failed(e)
    raise
