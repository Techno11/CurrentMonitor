############################################################################################################
################### Rename this file to secrets.py and set the below configs accordingly ###################
############################################################################################################


################### WIFI SETTINGS ###################
SSID="my_ssid"
PASSWORD="my_password"

# Leave as None for DHCP
STATIC=None

# To Use Staic IP, uncomment this dict
# STATIC= {
#     "ip": "10.0.0.2",
#     "subnet": "255.255.255.0",
#     "gateway": "10.0.0.1",
#     "DNS": "1.1.1.1"
# }

# Optional: two-letter WiFi regulatory country code (e.g. "US"). Leave as None for the firmware default.
COUNTRY=None

################### MQTT SETTINGS ###################
MQTT = {
    "server_ip": "10.0.100.5",
    "client_id": "spz_current_16n",
    "topic": "mux_current",
    "username": "test",
    "password": "test"
}

################### OTA UPDATES ###################
# Shared key that signs update commands (tools/ota_push.py uses the same secrets.py).
# Generate one with: python -c "import secrets; print(secrets.token_hex(32))"
# Leave as None to disable over-the-air updates.
OTA_KEY=None
