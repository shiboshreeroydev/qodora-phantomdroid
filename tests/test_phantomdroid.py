"""Unit + integration tests. No real phone needed: a fake `adb` script
simulates a device, and the QR/mirror servers are tested over HTTP."""
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import phantomdroid as pd

FAKE_ADB = r'''#!/usr/bin/env python3
import sys
args = sys.argv[1:]
# strip -s SERIAL
if args[:1] == ["-s"]:
    args = args[2:]
if args[:2] == ["devices", "-l"]:
    print("List of devices attached")
    print("192.168.1.6:5555       device product:panther model:Pixel_7 device:panther")
    print("R5CX123ABC             unauthorized")
elif args[:1] == ["version"]:
    print("Android Debug Bridge version 1.0.41")
elif args[:1] == ["connect"]:
    print("connected to " + args[1])
elif args[:1] == ["get-state"]:
    print("device")
elif args[:2] == ["exec-out", "screencap"]:
    sys.stdout.buffer.write(b"\x89PNG\r\n\x1a\nFAKEPNGDATA")
elif args[:1] == ["shell"]:
    cmd = " ".join(args[1:])
    if cmd.startswith("getprop ro.product.model"):
        print("Pixel 7")
    elif cmd.startswith("getprop"):
        print("14")
    elif cmd == "wm size":
        print("Physical size: 1080x2400")
    elif cmd == "wm density":
        print("Physical density: 420")
    elif cmd == "dumpsys battery":
        print("  level: 87\n  status: 2")
    elif cmd.startswith("pm list packages"):
        print("package:com.whatsapp\npackage:com.example.app")
    elif cmd.startswith("pm path"):
        print("package:/data/app/com.whatsapp/base.apk")
    elif cmd.startswith("echo"):
        print("phantomdroid-ok")
    else:
        print("ok:" + cmd)
else:
    print("Success")
'''


class FakeAdbMixin:
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.adb_path = Path(cls.tmp.name) / "adb"
        cls.adb_path.write_text(FAKE_ADB)
        cls.adb_path.chmod(cls.adb_path.stat().st_mode | stat.S_IEXEC)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()


class TestParsing(unittest.TestCase):
    def test_parse_devices(self):
        out = ("List of devices attached\n"
               "192.168.1.6:5555\tdevice product:panther model:Pixel_7\n"
               "R5CX123ABC\tunauthorized\n")
        devices = pd.parse_devices(out)
        self.assertEqual(len(devices), 2)
        self.assertEqual(devices[0]["serial"], "192.168.1.6:5555")
        self.assertEqual(devices[0]["model"], "Pixel_7")
        self.assertEqual(devices[1]["state"], "unauthorized")

    def test_parse_wm_size_and_battery(self):
        self.assertEqual(pd.parse_wm_size("Physical size: 1080x2400"), (1080, 2400))
        self.assertEqual(pd.parse_wm_size("Override size: 720x1600"), (720, 1600))
        self.assertEqual(pd.parse_battery_level("  level: 87"), 87)
        self.assertIsNone(pd.parse_battery_level("nothing"))

    def test_validation(self):
        self.assertTrue(pd.valid_package("com.whatsapp"))
        self.assertFalse(pd.valid_package("whatsapp"))
        self.assertFalse(pd.valid_package("com.whatsapp; rm -rf /"))
        self.assertTrue(pd.valid_hostport("192.168.1.6:5555"))
        self.assertTrue(pd.valid_hostport("192.168.1.6"))
        self.assertFalse(pd.valid_hostport("192.168.1.6:99999"))
        self.assertFalse(pd.valid_hostport("bad host!"))
        self.assertEqual(pd.with_default_port("192.168.1.6"), "192.168.1.6:5555")
        self.assertTrue(pd.valid_remote_path("/sdcard/Download/"))
        self.assertFalse(pd.valid_remote_path("relative/path"))


class TestMenu(unittest.TestCase):
    def test_menu_has_1_to_55(self):
        self.assertEqual(sorted(pd.MENU_LABELS), list(range(1, 56)))

    def test_video_visible_items(self):
        # Items readable in the reference video must match.
        self.assertEqual(pd.MENU_LABELS[1], "List devices")
        self.assertEqual(pd.MENU_LABELS[10], "Install APK")
        self.assertEqual(pd.MENU_LABELS[18], "Batch install")
        self.assertEqual(pd.MENU_LABELS[28], "Battery info")
        self.assertEqual(pd.MENU_LABELS[36], "Monitor performance")
        self.assertEqual(pd.MENU_LABELS[37], "Start screen sharing")
        self.assertIn("QR", pd.MENU_LABELS[38])
        self.assertEqual(pd.MENU_LABELS[44], "Check / install scrcpy")
        self.assertEqual(pd.MENU_LABELS[46], "Sync folder")

    def test_render_menu_wide_and_narrow(self):
        wide = pd.render_menu(width=130)
        self.assertIn("DEVICE MANAGEMENT", wide)
        self.assertIn("SCREEN SHARING", wide)
        self.assertIn("99. Exit", wide)
        narrow = pd.render_menu(width=60)
        self.assertIn("UTILITIES", narrow)

    def test_all_actions_wired(self):
        app = pd.PhantomDroid()
        self.assertEqual(sorted(app.actions()), list(range(1, 56)))


class TestAdbClient(FakeAdbMixin, unittest.TestCase):
    def setUp(self):
        self.adb = pd.AdbClient(adb_path=str(self.adb_path))

    def test_devices_and_ready(self):
        devices = self.adb.devices()
        self.assertEqual(len(devices), 2)
        ready = self.adb.ready_devices()
        self.assertEqual([d["serial"] for d in ready], ["192.168.1.6:5555"])

    def test_shell_and_screenshot_bytes(self):
        res = self.adb.shell("getprop ro.product.model", serial="192.168.1.6:5555")
        self.assertEqual(res.text, "Pixel 7")
        shot = self.adb.run(["exec-out", "screencap", "-p"],
                            serial="192.168.1.6:5555", binary=True)
        self.assertTrue(shot.raw.startswith(b"\x89PNG"))

    def test_missing_adb_is_clean_error(self):
        client = pd.AdbClient(adb_path="/nonexistent/adb")
        client.adb_path = "/nonexistent/adb"
        # path() falls back to discovery; force missing by monkeypatching find.
        original = pd.find_tool
        pd.find_tool = lambda name: None
        try:
            res = client.run(["devices"])
        finally:
            pd.find_tool = original
        self.assertEqual(res.returncode, 127)
        self.assertIn("menu 47", res.stderr)


class TestSessionServer(unittest.TestCase):
    def test_qr_join_flow(self):
        server = pd.SessionServer(port=0)
        # Port 0 is not usable for the advertised URL; bind a real free port.
        import socket
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        server.port = sock.getsockname()[1]
        sock.close()
        self.assertTrue(server.start())
        try:
            session = server.store.create()
            base = f"http://127.0.0.1:{server.port}"
            with urllib.request.urlopen(f"{base}/pc/{session.token}", timeout=5) as r:
                pc_page = r.read().decode()
            self.assertIn("Scan the QR to open Remote Android Screen", pc_page)
            self.assertIn(f"/join/{session.token}", pc_page)
            self.assertFalse(session.ready)
            with urllib.request.urlopen(f"{base}/join/{session.token}", timeout=5) as r:
                join_page = r.read().decode()
            self.assertIn("Session registered successfully", join_page)
            self.assertTrue(session.ready)
            self.assertEqual(session.phone_ip, "127.0.0.1")
            self.assertEqual(session.target, "127.0.0.1:5555")
            with urllib.request.urlopen(f"{base}/api/sessions", timeout=5) as r:
                data = json.loads(r.read().decode())
            self.assertEqual(data[0]["target"], "127.0.0.1:5555")
            # Unknown token is rejected.
            try:
                urllib.request.urlopen(f"{base}/join/nope", timeout=5)
                self.fail("expected HTTP error")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 410)
        finally:
            server.stop()


class TestMirrorServer(FakeAdbMixin, unittest.TestCase):
    def test_mirror_frame_and_auth(self):
        adb = pd.AdbClient(adb_path=str(self.adb_path))
        mirror = pd.MirrorServer(adb, "192.168.1.6:5555", port=0)
        mirror.start()
        try:
            with urllib.request.urlopen(mirror.url, timeout=5) as r:
                page = r.read().decode()
            self.assertIn("Remote Android Screen", page)
            with urllib.request.urlopen(mirror.url + "frame", timeout=5) as r:
                frame = r.read()
            self.assertTrue(frame.startswith(b"\x89PNG"))
            # Wrong token -> 403
            bad = mirror.url.replace(mirror.token, "wrongtoken")
            try:
                urllib.request.urlopen(bad, timeout=5)
                self.fail("expected 403")
            except urllib.error.HTTPError as exc:
                self.assertEqual(exc.code, 403)
            # Tap + key posts are accepted.
            for path, payload in (("tap", {"x": 0.5, "y": 0.5}),
                                  ("key", {"code": 3}),
                                  ("text", {"text": "hello world"})):
                req = urllib.request.Request(
                    mirror.url + path,
                    data=json.dumps(payload).encode(),
                    headers={"Content-Type": "application/json"})
                with urllib.request.urlopen(req, timeout=5) as r:
                    self.assertEqual(json.loads(r.read().decode()), {"ok": True})
        finally:
            mirror.stop()


class TestAutoInstallAdb(unittest.TestCase):
    def test_ensure_adb_auto_installs_when_missing(self):
        app = pd.PhantomDroid()
        calls = []
        state = {"path": None}
        app.adb.path = lambda: state["path"]

        def fake_install():
            calls.append(1)
            state["path"] = "/fake/platform-tools/adb"
            return True

        app.install_adb_official = fake_install
        self.assertTrue(app.ensure_adb())          # missing -> auto-install
        self.assertEqual(calls, [1])
        self.assertTrue(app.ensure_adb())          # now present -> no reinstall
        self.assertEqual(calls, [1])

    def test_ensure_adb_does_not_retry_forever(self):
        app = pd.PhantomDroid()
        app.adb.path = lambda: None
        calls = []
        app.install_adb_official = lambda: calls.append(1) or False
        self.assertFalse(app.ensure_adb())
        self.assertFalse(app.ensure_adb())         # second time: no new download
        self.assertEqual(calls, [1])


IPCONFIG_SAMPLE = """
Windows IP Configuration

Wireless LAN adapter Wi-Fi:

   IPv4 Address. . . . . . . . . . . : 192.168.0.105
   Subnet Mask . . . . . . . . . . . : 255.255.255.0
   Default Gateway . . . . . . . . . : 192.168.0.1

Ethernet adapter VMware Network Adapter VMnet8:

   IPv4 Address. . . . . . . . . . . : 192.168.126.1

Ethernet adapter vEthernet (WSL):

   IPv4 Address. . . . . . . . . . . : 172.28.0.1
"""


class TestLanCandidates(unittest.TestCase):
    def test_parse_ipconfig(self):
        rows = pd.parse_ipconfig(IPCONFIG_SAMPLE)
        self.assertEqual([r["ip"] for r in rows],
                         ["192.168.0.105", "192.168.126.1", "172.28.0.1"])
        self.assertIn("Wi-Fi", rows[0]["adapter"])
        self.assertEqual(rows[0]["gateway"], "192.168.0.1")

    def test_same_subnet(self):
        self.assertTrue(pd.same_subnet("192.168.0.105", "192.168.0.110"))
        self.assertFalse(pd.same_subnet("192.168.0.105", "192.168.1.110"))
        self.assertFalse(pd.same_subnet("192.168.0.105", "10.0.0.5"))

    def test_wifi_ranks_before_virtual(self):
        rows = pd.parse_ipconfig(IPCONFIG_SAMPLE)
        # Same ranking rule lan_ip_candidates uses.
        def rank(item):
            name = item["adapter"].lower()
            virtual = any(h in name for h in pd._VIRTUAL_HINTS)
            wifi = "wi-fi" in name
            return (virtual, not wifi)
        ranked = sorted(rows, key=rank)
        self.assertEqual(ranked[0]["ip"], "192.168.0.105")

    def test_private_ipv4(self):
        self.assertTrue(pd._is_private_ipv4("192.168.0.105"))
        self.assertTrue(pd._is_private_ipv4("10.0.0.5"))
        self.assertFalse(pd._is_private_ipv4("8.8.8.8"))
        self.assertFalse(pd._is_private_ipv4("169.254.1.1"))

    def test_session_server_port_fallback_and_self_test(self):
        import socket
        blocker = socket.socket()
        blocker.bind(("0.0.0.0", 0))
        busy_port = blocker.getsockname()[1]
        blocker.listen(1)
        try:
            server = pd.SessionServer(port=busy_port, lan_ip="127.0.0.1")
            self.assertTrue(server.start())
            try:
                self.assertNotEqual(server.port, busy_port)  # moved to free port
                session = server.store.create()
                self.assertTrue(server.self_test(session.token))
            finally:
                server.stop()
        finally:
            blocker.close()


class TestSafeZip(unittest.TestCase):
    def test_zip_slip_blocked(self):
        import zipfile
        with tempfile.TemporaryDirectory() as tmp:
            evil = Path(tmp) / "evil.zip"
            with zipfile.ZipFile(evil, "w") as zf:
                zf.writestr("../escape.txt", "x")
            with self.assertRaises(ValueError):
                pd.safe_extract_zip(evil, Path(tmp) / "out")


if __name__ == "__main__":
    unittest.main(verbosity=2)
