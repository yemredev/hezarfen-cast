#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for P0 security boundaries in hezarfen_daemon."""

import hmac
import importlib
import json
import os
import stat
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.request
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(REPO_ROOT, "daemon")
if DAEMON_DIR not in sys.path:
    sys.path.insert(0, DAEMON_DIR)


def _install_optional_stubs():
    """Provide minimal stubs only when dbus/gi are absent on minimal CI runners."""
    if "dbus" not in sys.modules:
        try:
            importlib.import_module("dbus")
        except ImportError:
            dbus_mod = types.ModuleType("dbus")
            dbus_srv = types.ModuleType("dbus.service")
            dbus_ml = types.ModuleType("dbus.mainloop")
            dbus_glib = types.ModuleType("dbus.mainloop.glib")

            class _Obj:
                def __init__(self, *a, **kw):
                    pass

            def _dec(*a, **kw):
                return lambda fn: fn

            dbus_srv.Object = _Obj
            dbus_srv.method = _dec
            dbus_srv.signal = _dec
            dbus_glib.DBusGMainLoop = lambda **kw: None
            dbus_glib.threads_init = lambda: None
            dbus_mod.service = dbus_srv
            dbus_mod.mainloop = dbus_ml
            dbus_mod.Boolean = bool
            dbus_mod.String = str
            dbus_mod.Int32 = int
            dbus_mod.Dictionary = dict
            dbus_mod.Array = list
            sys.modules["dbus"] = dbus_mod
            sys.modules["dbus.service"] = dbus_srv
            sys.modules["dbus.mainloop"] = dbus_ml
            sys.modules["dbus.mainloop.glib"] = dbus_glib

    if "gi" not in sys.modules:
        try:
            importlib.import_module("gi.repository.GLib")
        except ImportError:
            gi_mod = types.ModuleType("gi")
            gi_repo = types.ModuleType("gi.repository")
            glib_mod = types.ModuleType("gi.repository.GLib")
            glib_mod.PRIORITY_DEFAULT = 0
            glib_mod.timeout_add = lambda *a, **kw: 1
            glib_mod.timeout_add_seconds = lambda *a, **kw: 1
            glib_mod.unix_signal_add = lambda *a, **kw: 1
            gi_mod.require_version = lambda *a, **kw: None
            gi_repo.GLib = glib_mod
            gi_mod.repository = gi_repo
            sys.modules["gi"] = gi_mod
            sys.modules["gi.repository"] = gi_repo
            sys.modules["gi.repository.GLib"] = glib_mod


_install_optional_stubs()
import hezarfen_daemon as hd  # noqa: E402


class _FakeDaemon:
    def __init__(self):
        self.lock = threading.RLock()
        self.status = "idle"
        self.active_protocol = ""
        self.session_token = ""
        self.quality = "1080p60"
        self.audio_enabled = False
        self.config_epoch = 1
        self.lan_ip = "127.0.0.1"
        self.webrtc = None
        self.hls_started = False
        self.connected_calls = 0

    def is_cast_active(self):
        return self.status in ("connecting", "casting")

    def verify_session_token(self, candidate):
        return bool(self.session_token and candidate and hmac.compare_digest(str(candidate), self.session_token))

    def get_allowed_hosts(self):
        return {"127.0.0.1", "localhost", "::1"}

    def get_state_dict(self):
        return {"status": self.status, "config_epoch": self.config_epoch}

    def ensure_hls_stream(self):
        self.hls_started = True

    def notify_client_connected(self, *_args):
        self.connected_calls += 1

    def record_client_stats(self, *_args):
        pass

    def touch_web_client(self):
        pass


class SecurityP0Tests(unittest.TestCase):
    def setUp(self):
        self.fake = _FakeDaemon()
        self._orig_ref = hd.StreamHandler.daemon_ref
        self._orig_hls = hd.HLS_DIR
        self.tmp_hls = tempfile.mkdtemp(prefix="hezarfen-test-hls-")
        os.chmod(self.tmp_hls, 0o700)
        hd.HLS_DIR = self.tmp_hls
        hd.StreamHandler.daemon_ref = self.fake
        self.srv = hd.FastStreamingHTTPServer(("127.0.0.1", 0), hd.StreamHandler)
        self.port = self.srv.server_address[1]
        self.thr = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thr.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        hd.StreamHandler.daemon_ref = self._orig_ref
        hd.HLS_DIR = self._orig_hls
        for root, dirs, files in os.walk(self.tmp_hls, topdown=False):
            for f in files:
                try:
                    os.unlink(os.path.join(root, f))
                except Exception:
                    pass
            for d in dirs:
                try:
                    os.rmdir(os.path.join(root, d))
                except Exception:
                    pass
        try:
            os.rmdir(self.tmp_hls)
        except Exception:
            pass

    def _req(self, path, method="GET", body=None, headers=None):
        url = f"http://127.0.0.1:{self.port}{path}"
        req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=3) as resp:
                return resp.status, dict(resp.headers), resp.read()
        except urllib.error.HTTPError as err:
            return err.code, dict(err.headers), err.read()

    def test_lan_ip_and_ssrf_url_validation(self):
        self.assertTrue(hd._is_valid_lan_ip("192.168.1.50"))
        self.assertTrue(hd._is_valid_lan_ip("10.0.0.15"))
        self.assertFalse(hd._is_valid_lan_ip("127.0.0.1"))
        self.assertFalse(hd._is_valid_lan_ip("8.8.8.8"))
        self.assertFalse(hd._is_valid_lan_ip("192.168.1.50\r\nEvil: 1"))

        self.assertTrue(hd._is_safe_device_url("http://192.168.1.50:1900/desc.xml", expected_host="192.168.1.50"))
        self.assertFalse(hd._is_safe_device_url("http://127.0.0.1:8080/admin", expected_host="192.168.1.50"))
        self.assertFalse(hd._is_safe_device_url("http://192.168.1.99:1900/desc.xml", expected_host="192.168.1.50"))
        self.assertFalse(hd._is_safe_device_url("file:///etc/passwd"))

    def test_audio_monitor_never_returns_default_mic(self):
        with mock.patch("subprocess.check_output", side_effect=OSError("no pactl")):
            self.assertEqual(hd.detect_default_audio_monitor(), "")
        with mock.patch(
            "subprocess.check_output",
            side_effect=[
                "",
                "1\talsa_input.pci.analog-stereo\tPipeWire\ts16le\tRUNNING\n",
            ],
        ):
            self.assertEqual(hd.detect_default_audio_monitor(), "")

    def test_save_json_store_atomic_0600(self):
        with tempfile.TemporaryDirectory() as td:
            target = os.path.join(td, "sub", "keys.json")
            hd.save_json_store(target, {"192.168.1.50": "secret-key"})
            st = os.stat(target)
            self.assertEqual(stat.S_IMODE(st.st_mode), 0o600)
            self.assertEqual(hd.load_json_store(target), {"192.168.1.50": "secret-key"})

    def test_idle_blocks_all_stream_and_api_endpoints(self):
        code, _, _ = self._req("/api/status")
        self.assertEqual(code, 403)

        code, _, _ = self._req(
            "/api/webrtc/start",
            method="POST",
            body=b"{}",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 410)
        self.assertEqual(self.fake.status, "idle")

        code, _, _ = self._req("/stream.m3u8")
        self.assertEqual(code, 410)
        self.assertFalse(self.fake.hls_started)

        code, _, _ = self._req("/stream.ts")
        self.assertEqual(code, 410)

    def test_active_requires_valid_token_and_no_wildcard_cors(self):
        self.fake.status = "casting"
        self.fake.session_token = "tok123"

        code, _, _ = self._req("/api/status")
        self.assertEqual(code, 403)
        code, _, _ = self._req("/api/status?k=wrong")
        self.assertEqual(code, 403)

        code, hdrs, raw = self._req("/api/status?k=tok123")
        self.assertEqual(code, 200)
        self.assertNotIn("Access-Control-Allow-Origin", hdrs)
        self.assertEqual(json.loads(raw)["status"], "casting")

    def test_host_origin_and_content_type_enforced(self):
        self.fake.status = "casting"
        self.fake.session_token = "tok123"

        # DNS rebinding Host check
        code, _, _ = self._req("/api/status?k=tok123", headers={"Host": "evil.example:8989"})
        self.assertEqual(code, 403)

        # Cross-site Origin check
        code, _, _ = self._req(
            "/api/webrtc/start?k=tok123",
            method="POST",
            body=b"{}",
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
        )
        self.assertEqual(code, 403)

        # Non-JSON Content-Type rejected with 415
        code, _, _ = self._req(
            "/api/webrtc/start?k=tok123",
            method="POST",
            body=b"{}",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(code, 415)

        # Non-dict JSON body rejected with 400
        code, _, _ = self._req(
            "/api/webrtc/start?k=tok123",
            method="POST",
            body=b"[]",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 400)

    def test_hls_rejects_symlinks_and_arbitrary_filenames(self):
        self.fake.status = "casting"
        self.fake.session_token = "tok123"

        seg_ok = os.path.join(self.tmp_hls, "seg_00001.ts")
        with open(seg_ok, "wb") as f:
            f.write(b"TSDATA")
        code, _, data = self._req("/hls/tok123/seg_00001.ts")
        self.assertEqual(code, 200)
        self.assertEqual(data, b"TSDATA")

        # Symlink in HLS_DIR must be rejected (O_NOFOLLOW)
        with tempfile.NamedTemporaryFile(delete=False) as secret:
            secret.write(b"TOPSECRET")
            secret_path = secret.name
        try:
            os.symlink(secret_path, os.path.join(self.tmp_hls, "seg_00002.ts"))
            code, _, _ = self._req("/hls/tok123/seg_00002.ts")
            self.assertEqual(code, 404)
        finally:
            os.unlink(secret_path)

        # Arbitrary filename rejected
        with open(os.path.join(self.tmp_hls, "secret.txt"), "wb") as f:
            f.write(b"NOPE")
        code, _, _ = self._req("/hls/tok123/secret.txt")
        self.assertEqual(code, 404)

    def test_infer_brand_word_boundary(self):
        self.assertEqual(hd.infer_brand("Olga's TV"), "Smart TV")
        self.assertEqual(hd.infer_brand("LG OLED C3"), "LG")
        self.assertEqual(hd.infer_brand("webOS TV"), "LG")

    def test_daemon_has_no_wildcard_cors(self):
        with open(os.path.join(DAEMON_DIR, "hezarfen_daemon.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn("Access-Control-Allow-Origin", src)

    def test_stderr_drain_bounds_memory(self):
        r_fd, w_fd = os.pipe()
        os.write(w_fd, b"X" * 20000)
        os.close(w_fd)
        fake_proc = types.SimpleNamespace(stderr=os.fdopen(r_fd, "rb"))
        buf = hd._start_stderr_drain(fake_proc, max_bytes=4096)
        import time as _t
        for _ in range(40):
            if len(buf) == 4096:
                break
            _t.sleep(0.02)
        fake_proc.stderr.close()
        self.assertEqual(len(buf), 4096)


if __name__ == "__main__":
    unittest.main()
