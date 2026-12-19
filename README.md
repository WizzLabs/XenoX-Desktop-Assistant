# XenoX — Your personal AI assistant.

Developed and maintained by WizzLabs.

Use your voice or keyboard to ask questions, work with documents and control
supported desktop applications. XenoX is free to download and use under the
[applicable licenses](#licensing). External AI providers may charge for usage.

![XenoX Liquid Glass desktop with animated assistant visualization](images/desktop.png)

## Features

- **Liquid Glass** combines a responsive, audio-reactive orb with live system
  graphs, conversation history and activity details.
- **Voice and text** use Gemini Live with mute, interrupt and push-to-talk controls.
- **Desktop automation** covers browser tasks, file operations, reminders and
  screen questions. Review permission requests on the desktop.
- **Accountless mobile control** pairs your phone over the same local network.
  You choose which capabilities to grant and can revoke access at any time.

## Initial pre-release

[Downloads and corresponding source](https://github.com/WizzLabs/XenoX-Desktop-Assistant/releases/tag/v0.1.0)
are for evaluation. Dedicated security testing and native runtime validation
are incomplete. Read the [distribution and source guide](licenses/DISTRIBUTION.md)
and the release notes before installation.

## Platform status

| Platform | Validation |
| --- | --- |
| Windows x86-64 | EXE with x64 application. Rebuilt installer runtime unverified. |
| Linux x86-64 | AppImage and DEB (amd64). Native operation unverified. |
| macOS Apple silicon (arm64) | Ad-hoc signed DMG, not notarized. Native operation unverified. |
| Mobile browsers | Simulated pairing and browser checks only. Physical phone and certificate compatibility unverified. |

## Run from source

Use a clean virtual environment. The regression environment uses Python 3.13.
From the source directory run

```sh
python -m venv .venv
# Windows PowerShell
.\.venv\Scripts\Activate.ps1
# Linux or macOS shell instead
# source .venv/bin/activate
python -m pip install -r requirements.txt
python main.py
```

Enter your own Gemini key in the first-run setup. Keep secrets out of source
control. [Example settings](config/xenox.example.json) show non-secret
preferences for the desktop. Use the setup screen to create your local profile.

Voice requires a microphone and
speakers. Gemini processes audio and submitted content remotely. Provider quotas
and charges may apply. Grant OS access only for features you want to use.
Playwright automation needs a compatible browser. Media conversion needs working
FFmpeg and FFprobe binaries. Optional speech engines are separate from Live.

## Tools and recovery

XenoX supports memory, screen questions, app controls, documents, browser tasks,
search, monitoring and reminders. Support varies by OS and installed applications.
Review the full approval preview before confirming an action. The Live tool policy
disables generated program execution and computer power and Wi-Fi changes.
Ordered plans stop at the first unverified result. A cancelled external operation
may still finish. Inspect Activity and the affected application before retrying.
Undo is limited to registered operations in the current process.

## XenoX Link · local network only in v0.1.0

<img src="images/mobile.png" alt="XenoX mobile controller with a simulated conversation" width="290">

*Interface previews show an earlier desktop build and simulated phone session.*

Keep both devices on the same trusted local network. Link is disabled at launch.
No account, public hosting, domain, subscription or tunnel is needed. AI requests
may still require Internet access. Guest Wi-Fi and client isolation can block
device-to-device connections.

1. Open **Devices**, select the desktop's private Wi-Fi or Ethernet IPv4 address
   and choose **Enable local Link**. Allow inbound TCP 8767 only on your trusted
   private network if the OS asks. Do not forward this port.
2. Choose **Export phone certificate**. Transfer only the public .cer file directly
   to your own phone. Verify its SHA-256 fingerprint against the desktop before
   installing it as a trusted CA. On iOS follow [Apple’s certificate trust instructions](https://support.apple.com/en-us/102390).
   On Android use the system credential settings for CA certificates. If your
   browser or device policy disallows trust, stop. Never bypass certificate warnings.
3. Open the displayed HTTPS address ending in /pwa/. Install the PWA before
   pairing if your platform isolates installed storage. Use **Pair new device**
   and scan the QR with the phone camera or enter the six digits in the PWA.
   Connect within two minutes, compare fingerprints, select permissions and
   approve on the desktop. A code alone never grants access.
4. Trusted phones reconnect while enabled. Sessions last up to eight hours.
   **Disconnect** ends one session, **Revoke** removes trust and **Disconnect
   all and disable** stops Link. Closing the dialog leaves Link enabled. Remove
   the certificate from the phone when retiring Link.

The desktop binds only to the selected private IPv4 address and accepts clients
on that subnet. The public certificate is specific to this setup. Its signing
key is discarded and the server key is encrypted using OS-protected material.
Keep the desktop IP stable with a router DHCP reservation if possible. After
a network change refresh adapters and re-enable Link. A new address changes
the browser origin and requires fresh trust and pairing. Renew certificate trust
when the local certificate expires or changes. Remove old grants and certificates.

Status is included. Optional grants cover verified assistant mute, isolated Gemini
questions and requests sent to the current desktop conversation after local
confirmation. Desktop task submission does not verify completion. Existing
tool approvals still apply. Cross-network transport is experimental and disabled.

## Local data

Source runs keep settings and credentials under config/ and memory under memory/.
Windows uses per-user DPAPI for stored provider and routing credentials. Other
platforms currently rely on file permissions. Protect local records, legacy files,
plugins, logs, browser profiles, certificates and backups. Never include them in a release.

With the app closed, use the following commands from the source directory to
transfer voice, media resolution, thinking and proactive audio preferences only.

```sh
python -m tools.preferences export preferences.json
python -m tools.preferences import preferences.json
```

## Packaging

See the [native build guide](tools/packaging/README.md) and
[manual build workflow](.github/workflows/native-packages.yml). Review distribution
rights for each platform before sharing binaries.

## Licensing

XenoX is developed and maintained by WizzLabs. The project source is available
under the [MIT License](LICENSE). Copyright (c) 2026 WizzLabs.

Third-party components retain their own licenses and copyright notices.
The desktop application uses GPLv3-licensed PyQt6. Distributing the combined
application requires compliance with GPLv3, including providing corresponding
source. See the [distribution requirements](licenses/NOTICES.md),
[credits](licenses/CREDITS.txt) and [license texts](licenses/DEPENDENCIES.txt).

