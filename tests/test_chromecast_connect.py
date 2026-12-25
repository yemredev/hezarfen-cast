#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for connecting to Android TV / Chromecast."""

import os
import sys
import threading
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_security_p0  # noqa: E402,F401  (adds daemon/ to sys.path and stubs dbus/gi when absent)
import hezarfen_daemon as hd  # noqa: E402


class ChromecastConnectTests(unittest.TestCase):
    def _connect(self, dev):
        hosts, done = [], threading.Event()

        def from_host(host, **_kw):
            hosts.append(host)
            raise ConnectionError("stop here")

        dashcast = types.ModuleType("pychromecast.controllers.dashcast")
        dashcast.DashCastController = object
        modules = {
            "pychromecast": types.ModuleType("pychromecast"),
            "pychromecast.controllers": types.ModuleType("pychromecast.controllers"),
            "pychromecast.controllers.dashcast": dashcast,
        }
        modules["pychromecast"].get_chromecast_from_host = from_host
        daemon = hd.HezarfenCastDaemon.__new__(hd.HezarfenCastDaemon)
        daemon.cast_attempt_id = 1
        daemon.get_session_token = lambda: "tok"
        daemon._fail_cast_connection = lambda *_a: done.set()
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.object(hd, "get_lan_ip", return_value="127.0.0.1"):
            daemon._start_chromecast(dev)
            self.assertTrue(done.wait(5))
        return hosts[0][3]

    def _cast(self, app_opens_at, session_id=None):
        """Run a cast on a fake clock; the TV page polls 2 s after the app opens."""
        clock, outcome, done = [1000.0], [], threading.Event()
        daemon = hd.HezarfenCastDaemon.__new__(hd.HezarfenCastDaemon)

        class Cast(mock.MagicMock):
            @property
            def app_id(self):
                return "dash" if clock[0] - 1000 >= app_opens_at else None

        def sleep(secs):
            clock[0] += secs
            if clock[0] - 1000 >= app_opens_at + 2:
                daemon.last_web_poll_ts = clock[0]

        cast = Cast()
        cast.socket_client.receiver_controller.launch_failure = None
        cast.media_controller.status.media_session_id = session_id
        dashcast = mock.MagicMock()
        dashcast.DashCastController.return_value.supporting_app_id = "dash"
        chromecast = mock.MagicMock()
        chromecast.get_chromecast_from_host.return_value = cast
        modules = {
            "pychromecast": chromecast,
            "pychromecast.controllers": mock.MagicMock(),
            "pychromecast.controllers.dashcast": dashcast,
        }
        daemon.lock = threading.RLock()
        daemon.cast_attempt_id, daemon.active_device_id = 1, "tv"
        daemon.catchup_gen = daemon.active_web_clients = daemon.last_web_poll_ts = 0
        daemon.audio_enabled = False
        daemon.webrtc = mock.Mock(available=True)
        daemon.get_session_token = lambda: "tok"
        daemon._catchup_chromecast_live_edge = lambda *_a: None
        daemon._confirm_cast_approved = lambda *_a: (outcome.append("casting"), done.set())
        daemon._fail_cast_connection = lambda *_a: (outcome.append("failed"), done.set())
        with mock.patch.dict(sys.modules, modules), \
             mock.patch.object(hd, "get_lan_ip", return_value="127.0.0.1"), \
             mock.patch.object(hd, "time", mock.Mock(time=lambda: clock[0], sleep=sleep)):
            daemon._start_chromecast({"id": "tv", "name": "TV", "address": "127.0.0.1"})
            self.assertTrue(done.wait(5))
        return outcome, cast.media_controller.play_media.called

    def test_slow_app_launch_is_not_cancelled_by_the_fallback(self):
        self.assertEqual(self._cast(app_opens_at=34), (["casting"], False))

    def test_fallback_reports_failure_when_nothing_plays(self):
        self.assertEqual(self._cast(app_opens_at=9999), (["failed"], True))
        self.assertEqual(self._cast(app_opens_at=9999, session_id=1), (["casting"], True))

    def test_model_is_always_a_string(self):
        dev = {"id": "chromecast-x", "name": "TV", "address": "127.0.0.1"}
        self.assertEqual(self._connect(dev), "")
        self.assertEqual(self._connect({**dev, "model": None}), "")
        self.assertEqual(self._connect({**dev, "model": "MiTV"}), "MiTV")


if __name__ == "__main__":
    unittest.main()
