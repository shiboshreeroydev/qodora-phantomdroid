# Qodora PhantomDroid v1.0.3

Real-world Android device manager + screen-sharing console for **your own
authorized Android phone**, rebuilt from the reference video workflow:
menu **1–55**, QR session registration, then **37. Start screen sharing**.

> **Honest scope:** Everything runs through official **ADB**. The phone must
> have Developer options + USB/Wireless Debugging ON and must tap **Allow**
> on the authorization prompt. The QR code only registers the phone's local
> IP with this PC — it installs nothing and bypasses nothing. There is no
> stealth mode, no hidden payload, and no access to other people's phones.
> Original Qodora code; not affiliated with HexSec.

![Preview](preview.png)

## Quick start (Windows)

1. Install **Python 3.10+** from python.org — tick **"Add python.exe to PATH"**.
2. Double-click **`run_windows.bat`** (installs the small `qrcode` package once).
3. ADB is **auto-installed on first run** if missing — official Google
   platform-tools download into `tools\` (no admin rights needed).
   Menu **47** can re-download it any time.
4. Phone setup (one time):
   - Settings → About phone → tap **Build number** 7 times
   - Settings → Developer options → **USB debugging ON**
   - Connect USB cable, unlock phone, tap **Allow USB debugging**
5. Menu **1** (List devices) → **4** (Device info) → **37** (Start screen sharing).

Smooth sharing needs **scrcpy** — menu **44** downloads the official
Genymobile release into `tools\`. Without scrcpy, menu 37 opens a built-in
browser mirror on `127.0.0.1` (ADB screenshots, click = tap, Back/Home/
Recents/Power/Volume buttons, send text). Lower FPS, still fully usable.

## QR session flow (like the video)

1. PC and phone on the **same Wi-Fi**.
2. Menu **38. Generate QR session** → browser opens
   *"Scan the QR to open Remote Android Screen"*.
3. Scan with the phone camera → phone shows
   *"Remote Android Screen Ready — Session registered successfully."*
4. Back in the console: menu **37** → pick the **[READY]** session
   (e.g. `192.168.1.6:5555`) → screen sharing starts.

QR sessions use a random token and expire in **30 minutes**. Menu 38 lists
the PC's network addresses (pick the Wi-Fi/Ethernet the phone uses — a
VMware/VirtualBox/WSL address is unreachable from the phone), auto-allows
the Windows Firewall port, self-tests the server, and only then shows the QR.
Keep the console open while scanning.
If ADB connect fails after scanning, Android still needs debugging
authorization — do one of these first:

- **USB once:** connect cable → menu **49. Enable WiFi ADB** (switches the
  phone to TCP/IP 5555 and connects automatically), or
- **Android 11+:** menu **48. Pair wireless debugging** with the pairing
  IP:port + 6-digit code from the phone.

**Phone says "site cannot be reached"?** In order:
1. Phone and PC on the **same Wi-Fi** (mobile data off on the phone).
2. Right-click **`allow_firewall_admin.bat` → Run as administrator** once
   (Windows Firewall blocking Python is the #1 cause), then menu 38 again
   for a **new** QR — old QR links die when the console closes.
3. In menu 38 pick the correct Wi-Fi/Ethernet IP, not a virtual adapter.
4. Keep the PhantomDroid console open while scanning.

## Menu (1–55, 99 exit)

| # | Feature | # | Feature | # | Feature |
|---|---------|---|---------|---|---------|
| 1 | List devices | 19 | List files | 37 | Start screen sharing |
| 2 | Connect WiFi | 20 | Push file to device | 38 | Generate QR session |
| 3 | Disconnect device | 21 | Pull file from device | 39 | Custom screen sharing |
| 4 | Device info | 22 | Create folder | 40 | Stop screen sharing |
| 5 | Restart PhantomDroid | 23 | Delete file/folder | 41 | Stop all sharing |
| 6 | Check connection | 24 | Rename / move | 42 | Show active sessions |
| 7 | Execute shell command | 25 | File info + SHA-256 | 43 | Multi-device sharing |
| 8 | Get device logs | 26 | Take screenshot | 44 | Check / install scrcpy |
| 9 | Reboot device | 27 | Pull folder (photos) | 45 | Record screen |
| 10 | Install APK | 28 | Battery info | 46 | Sync folder |
| 11 | Uninstall app | 29 | Memory info | 47 | Check / install ADB |
| 12 | List packages | 30 | CPU info | 48 | Pair wireless debugging |
| 13 | Package info | 31 | Storage info | 49 | Enable WiFi ADB (USB) |
| 14 | Clear app data | 32 | Running processes | 50 | Bug report |
| 15 | Force stop app | 33 | Network info | 51 | Remote keys |
| 16 | Start app | 34 | System properties | 52 | Send text to phone |
| 17 | Backup app | 35 | Apps with size | 53 | Tap / swipe |
| 18 | Batch install | 36 | Monitor performance | 54 | Open phone settings |
| | | | | 55 | Export device report |

Items 1–18 and 28–46 are read directly from the video. Items 19–27 and
47–55 were hidden behind the phone in the video, so they are rebuilt as
File Management and Utilities in the same style.

## Output folders

Everything is saved under `output\`: `screenshots\`, `recordings\`,
`logs\`, `backups\<package>\`, `downloads\`, `sync\`, `reports\`.
Downloaded ADB/scrcpy live in `tools\`. Settings in `config.json`.

## Honest limits

- **Backup app (17)** copies the APK file(s) only. Android blocks private
  app data without root/app permission — login data is *not* backed up.
- **Record screen (45)** uses Android `screenrecord`: max 180s, no audio.
- **Apps with size (35)** measures APK size, not data/cache.
- iPhone/iOS is not supported (ADB is Android-only).
- Destructive actions (uninstall, clear data, delete, reboot) always ask
  for confirmation first.

## CLI

```bash
python phantomdroid.py            # interactive console
python phantomdroid.py --check    # ADB / scrcpy / QR / LAN IP status
python phantomdroid.py --menu     # print menu only
python phantomdroid.py --version
```

Linux/macOS: `pip install qrcode`, install `adb` + `scrcpy` from your
package manager, then `python3 phantomdroid.py`.

## Tests

```bash
python -m unittest discover -s tests -v
```

13 tests: menu 1–55 wiring, video-visible labels, ADB parsing/validation
with a fake `adb`, QR join flow over HTTP, browser-mirror frame + token
auth + tap/key/text, and zip-slip protection. No real phone needed.

## Security notes

- QR server binds your LAN with a random, expiring token; the browser
  mirror binds **127.0.0.1 only** with its own token.
- Downloads come only from Google (`dl.google.com`) and Genymobile's
  official GitHub releases, only when you confirm in the menu.
- Only manage phones you own or are explicitly authorized to manage.

MIT License · Qodora Software Solution Service Ltd.
