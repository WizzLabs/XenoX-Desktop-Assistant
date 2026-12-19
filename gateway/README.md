# XenoX Device Gateway

This service is a routing relay only. It stores paired public identities, hashed desktop routing tokens, pairing state, and revocation state in SQLite. It does not run an LLM or execute Android capabilities.

For local development:

```powershell
$env:XENOX_GATEWAY_ADMIN_TOKEN = '<a long random value>'
python -m gateway.app
```

The development process binds to `127.0.0.1:8765`. Production deployment must place the ASGI app behind a public HTTPS reverse proxy with a valid certificate and WebSocket forwarding, or run Uvicorn with an equivalent trusted TLS configuration. Android always requires HTTPS/WSS. The Python desktop transport's cleartext exception is limited to explicit localhost tests.

Pairing from the desktop:

```powershell
python -m devices.pairing start   --gateway https://gateway.example
python -m devices.pairing status  --gateway https://gateway.example --pairing-id <id>
python -m devices.pairing approve --gateway https://gateway.example --pairing-id <id>
```

The administrator token is read only from `XENOX_GATEWAY_ADMIN_TOKEN`, never a command-line argument. Enter the start response's pairing ID and code in the Android app. Before approval, use `status` to compare the claimed device ID/name/fingerprint with the phone.

The approval command stores the returned per-device desktop token in ignored `config/devices.json`. On XenoX startup, `devices.bootstrap` creates a reconnecting gateway transport for each stored record. Revocation is available through `python -m devices.pairing revoke --gateway ... --device-id ...`.

Each paired device has durable capability grants. Android v0.1 pairings receive only the six resident Stage 0.1 grants: `device.ping`, `device.info`, `device.status`, `device.battery`, `device.network`, and `device.capabilities`. The gateway rejects commands outside that device's grant set and relays `device.capabilities.changed` so the desktop can synchronize current availability.

TLS termination, external hosting, account-level administration, backup/rotation, and real-phone verification are deployment responsibilities and are not claimed by the local test suite.
