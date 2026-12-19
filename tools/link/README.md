# XenoX Link operator handoff

No deployment has occurred. The end user needs no server account. The publisher
operates a trusted, dedicated HTTPS origin. TLS terminates at Caddy. The relay
can see forwarded messages in memory. Never enable request body logging,
analytics, shared caches, proxy retries or WebSocket recording. The relay does
not persist chats, credentials, invitations or device mappings. The PWA caches
only its shell and stores the non-extractable phone key in IndexedDB. Gemini
receives approved questions. Live tasks enter the current desktop conversation.

## Publisher configuration after separate authorization

1. Select one Linux server and a hostname such as link.example.org. Point DNS
   there, permit public TCP 443 and port 80 for certificate issuance. Do not
   expose port 8787 or any desktop port. Use a direct Caddy origin so rate
   limits see the real client address. Configure upstream connection and abuse
   limits before public rollout.
2. Create an unprivileged xenox-link service user. Stage only gateway/__init__.py,
   gateway/link_relay.py, gateway/remote_control.py and the eight PWA shell files
   listed in ASSETS under /opt/xenox-link with their relative paths intact.
   Create a Python 3.13 venv at /opt/xenox-link/venv and install the dependencies
   from tools/link/requirements.txt. No desktop config, browser profile, user
   keys or Gemini credentials belong on this host.
3. Set XENOX_LINK_ORIGIN=https://link.example.org in /etc/xenox-link.env
   with no trailing path. Install the supplied systemd unit. Give Caddy the
   matching LINK_HOST=link.example.org environment variable and Caddyfile.
   Use one relay process. Concurrent processes cannot share in-memory sockets.
4. Supply the same HTTPS origin through XENOX_LINK_ORIGIN on the desktop for
   pilot use. For distribution set the fallback in gateway/link.py once before
   freezing. Users should never edit an endpoint. Windows uses DPAPI. macOS and
   Linux require the declared keyring dependency and an unlocked Keychain or
   Secret Service. Keep this origin stable across application updates.

## Later physical trial

On a desktop with the assistant running, select Devices, enable trusted access,
then Pair new device. Install /pwa/ on the phone before pairing if desired.
Use the phone camera or supported in-app scanner, or type six digits and Connect.
Compare the fingerprint on both screens, choose grants, and approve locally.
Repeat with a second browser using a new invitation. Switch from Wi-Fi to
cellular with the PWA foregrounded. Request status and a harmless question.
Exercise the desktop approval prompt, cancel a pending request, disconnect a
single phone, then revoke it. Confirm the other phone remains usable. Disable
Link before finishing. Legacy Mobile tunnel sessions have independent controls.

## Limits

The routing identifier is a hash of the desktop public key, never an access
token. The browser remembers one desktop per origin. A fresh challenge and
signature are required per request. Pairing codes expire after 120 seconds.
A session lasts up to eight hours. Enable again or use Grants to allow a new
session after expiry or disconnection. Trust survives disable until revoked.
The connector retries with jitter up to 60 seconds. Status refreshes on network
return and foregrounding, then roughly once per minute. No command replay.

Single-node pilot only. In-process ceilings are 2,000 connected desktops,
8,192 pending challenges and 12 concurrent RPCs per desktop. Pairing challenge
limits are five per source IP and 300 total per minute. These are guardrails,
not measured capacity. Carrier NAT can cause shared throttling. Add sharded
routing and shared abuse budgets before scaling. A relay restart drops in-flight
requests. Check the desktop before retrying. One phone doing one status refresh
per minute produces 2,880 HTTPS requests per full day. The relay is trusted
with plaintext in transit between TLS legs. There is no end-to-end encryption.
