#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for v1.2.0 stability fixes & SHA-256 verified updater."""

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(REPO_ROOT, "daemon")
if DAEMON_DIR not in sys.path:
    sys.path.insert(0, DAEMON_DIR)

import hezarfen_updater as upd  # noqa: E402
import hezarfen_webrtc as wrtc  # noqa: E402


class _BytesResp:
    def __init__(self, data_bytes, status=200):
        self._buf = io.BytesIO(data_bytes)
        self.status = status
        self.headers = {}

    def read(self, n=-1):
        return self._buf.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class WebRTCCountedSymmetryTests(unittest.TestCase):
    def test_failed_offer_never_emits_disconnect_decrement(self):
        events = []
        mgr = wrtc.WebRTCManager(on_client_change=lambda ip, conn: events.append((ip, conn)))
        fake_glib = mock.MagicMock()
        fake_glib.idle_add.side_effect = lambda fn, *a: None
        with mock.patch.object(wrtc, "GST_WEBRTC_AVAILABLE", True), \
             mock.patch.object(wrtc, "GLib", fake_glib, create=True):
            sid, _sdp, err = mgr.create_session("192.168.1.50", {}, "1080p60", False, "", timeout=0.05)
        self.assertIsNone(sid)
        self.assertIn("timeout", err.lower())
        self.assertEqual(events, [])

    def test_counted_session_emits_true_then_single_false(self):
        events = []
        mgr = wrtc.WebRTCManager(on_client_change=lambda ip, conn: events.append((ip, conn)))

        def fake_idle(fn, *a):
            if fn.__name__ == "start_on_glib":
                sess = fn.__self__
                sess.offer_sdp = "v=0\r\n"
                sess.offer_event.set()
            return 1

        fake_glib = mock.MagicMock()
        fake_glib.idle_add.side_effect = fake_idle
        with mock.patch.object(wrtc, "GST_WEBRTC_AVAILABLE", True), \
             mock.patch.object(wrtc, "GLib", fake_glib, create=True):
            sid, sdp, err = mgr.create_session("192.168.1.50", {}, "1080p60", False, "", timeout=1.0)
            self.assertEqual(err, "")
            self.assertTrue(sid)
            self.assertTrue(sdp)
            mgr.close_session(sid)
            mgr.close_session(sid)  # duplicate close must not double-decrement

        self.assertEqual(events, [("192.168.1.50", True), ("192.168.1.50", False)])


class VerifiedUpdaterTests(unittest.TestCase):
    def test_asset_selection_and_sha256_parsing(self):
        assets = [
            {
                "name": "hezarfen-cast_1.3.0_all.deb",
                "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/hezarfen-cast_1.3.0_all.deb",
            },
            {
                "name": "hezarfen-cast-1.3.0-1.fc45.noarch.rpm",
                "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/hezarfen-cast-1.3.0-1.fc45.noarch.rpm",
            },
            {
                "name": "hezarfen-cast-1.3.0-linux.tar.gz",
                "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/hezarfen-cast-1.3.0-linux.tar.gz",
            },
            {
                "name": "SHA256SUMS.txt",
                "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/SHA256SUMS.txt",
            },
        ]
        self.assertEqual(upd.select_release_assets(assets, "deb")[0]["name"], "hezarfen-cast_1.3.0_all.deb")
        self.assertEqual(upd.select_release_assets(assets, "rpm")[0]["name"], "hezarfen-cast-1.3.0-1.fc45.noarch.rpm")
        self.assertEqual(upd.select_release_assets(assets, "user_install")[0]["name"], "hezarfen-cast-1.3.0-linux.tar.gz")

        self.assertTrue(upd.is_safe_asset_url(assets[0]["browser_download_url"]))
        self.assertFalse(upd.is_safe_asset_url("https://evil.example/hezarfen.deb"))

        sums = upd.parse_sha256sums("a" * 64 + "  dist/hezarfen-cast-1.3.0-linux.tar.gz\n")
        self.assertEqual(sums["hezarfen-cast-1.3.0-linux.tar.gz"], "a" * 64)

    def test_safe_extract_tarball_rejects_traversal(self):
        with tempfile.TemporaryDirectory() as tmpd:
            bad_tar = os.path.join(tmpd, "bad.tar.gz")
            with tarfile.open(bad_tar, "w:gz") as tf:
                info = tarfile.TarInfo("../escape.txt")
                data = b"bad"
                info.size = len(data)
                tf.addfile(info, io.BytesIO(data))
            dest = os.path.join(tmpd, "out")
            os.makedirs(dest)
            with self.assertRaises(ValueError):
                upd.safe_extract_tarball(bad_tar, dest)

    def test_install_update_blocks_active_cast_and_bad_sha256(self):
        with tempfile.TemporaryDirectory() as tmpd:
            st_file = os.path.join(tmpd, "upd.json")
            mgr = upd.UpdateReminderManager("1.2.0", state_file=st_file, install_method="user_install")
            ok, msg = mgr.install_update(is_cast_active=lambda: True)
            self.assertFalse(ok)
            self.assertIn("Stop casting", msg)

            # Build valid tarball but provide mismatched SHA256SUMS.txt
            tar_buf = io.BytesIO()
            with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
                script = b"#!/bin/sh\nexit 0\n"
                ti = tarfile.TarInfo("hezarfen-cast-1.3.0/install.sh")
                ti.size = len(script)
                tf.addfile(ti, io.BytesIO(script))
            tar_bytes = tar_buf.getvalue()
            good_sha = hashlib.sha256(tar_bytes).hexdigest()
            bad_sha = ("0" if good_sha[0] != "0" else "1") + good_sha[1:]

            rel_json = json.dumps({
                "tag_name": "v1.3.0",
                "html_url": "https://github.com/yemredev/hezarfen-cast/releases/tag/v1.3.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {
                        "name": "hezarfen-cast-1.3.0-linux.tar.gz",
                        "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/hezarfen-cast-1.3.0-linux.tar.gz",
                    },
                    {
                        "name": "SHA256SUMS.txt",
                        "browser_download_url": "https://github.com/yemredev/hezarfen-cast/releases/download/v1.3.0/SHA256SUMS.txt",
                    },
                ],
            }).encode("utf-8")

            def fake_open(req, timeout=8.0):
                u = req.full_url
                if u.endswith("/releases/latest"):
                    return _BytesResp(rel_json)
                if u.endswith("SHA256SUMS.txt"):
                    return _BytesResp(f"{bad_sha}  hezarfen-cast-1.3.0-linux.tar.gz\n".encode("utf-8"))
                return _BytesResp(tar_bytes)

            runner_calls = []
            mgr.opener = fake_open
            ok, msg = mgr.install_update(
                is_cast_active=lambda: False,
                runner=lambda cmd, **_kw: runner_calls.append(cmd) or mock.MagicMock(returncode=0),
                schedule_restart=False,
            )
            self.assertFalse(ok)
            self.assertIn("SHA-256", msg)
            self.assertEqual(runner_calls, [])

            # Now return matching SHA-256 and verify install.sh --skip-deps --no-start is invoked
            def fake_open_good(req, timeout=8.0):
                u = req.full_url
                if u.endswith("/releases/latest"):
                    return _BytesResp(rel_json)
                if u.endswith("SHA256SUMS.txt"):
                    return _BytesResp(f"{good_sha}  hezarfen-cast-1.3.0-linux.tar.gz\n".encode("utf-8"))
                return _BytesResp(tar_bytes)

            mgr.opener = fake_open_good
            ok, msg = mgr.install_update(
                is_cast_active=lambda: False,
                runner=lambda cmd, **_kw: runner_calls.append(cmd) or mock.MagicMock(returncode=0),
                schedule_restart=False,
            )
            self.assertTrue(ok)
            self.assertIn("1.3.0", msg)
            self.assertEqual(len(runner_calls), 1)
            self.assertIn("--skip-deps", runner_calls[0])
            self.assertIn("--no-start", runner_calls[0])


if __name__ == "__main__":
    unittest.main()
