# Changelog

## v1.0.3
- Menu 38 network diagnostic: shows PC IP + router gateway, asks for the
  phone IP, checks same-subnet and pings the phone — stops with a clear
  "different networks" error instead of a dead QR.
- Menu 38 offers USB-direct screen sharing when a USB phone is connected
  (no QR / Wi-Fi needed).
- Auto-launches the elevated firewall fix when Windows Firewall needs
  Administrator permission.

## v1.0.2
- Fixed phone "site cannot be reached" on the QR page: menu 38 lists PC
  network adapters (ipconfig) so the real Wi-Fi/Ethernet IP is chosen,
  virtual VMware/WSL adapters rank last.
- `allow_firewall_admin.bat` (self-elevating) allows the QR port through
  Windows Firewall; automatic firewall-allow attempt in menu 38.
- QR server self-test before showing the QR, port fallback if 8765 is
  busy, QR validity extended to 30 minutes.

## v1.0.1
- ADB auto-installs on first run (official Google platform-tools) —
  menu 1 no longer fails with "ADB not found".
- `run_windows.bat` ADB preflight, read-only-folder fallback for tools,
  Unix executable-bit restore after zip extraction, ADB run verification.

## v1.0.0
- First release: menu 1–55 Android device/app/file/system management,
  QR session registration (menu 38), screen sharing via scrcpy or the
  built-in browser mirror (menu 37), wireless pairing, USB → WiFi ADB,
  official ADB/scrcpy download, screen recording, folder sync, reports.
  Own authorized phone only; ADB authorization required.
