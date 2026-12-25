#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for update notifications and for updating while the Dock plugin is running."""

import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_security_p0  # noqa: E402,F401  (adds daemon/ to sys.path and stubs dbus/gi when absent)
import hezarfen_daemon as hd  # noqa: E402


class _StopInit(Exception):
    pass


class DaemonBusNameTests(unittest.TestCase):
    def test_init_keeps_bus_name(self):
        daemon = hd.HezarfenCastDaemon.__new__(hd.HezarfenCastDaemon)
        bus_name = object()
        with mock.patch.object(hd.dbus.service.Object, "__init__", lambda *_a, **_kw: None), \
             mock.patch.object(hd, "get_lan_ip", side_effect=_StopInit):
            with self.assertRaises(_StopInit):
                daemon.__init__(bus_name)
        self.assertIs(daemon.bus_name, bus_name)



class DockPluginInstallTests(unittest.TestCase):
    def test_installer_never_overwrites_loaded_plugin_in_place(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "install.sh"), encoding="utf-8") as f:
            copies = [line for line in f if "libhezarfen-dock-plugin.so" in line and "cp " in line]
        self.assertEqual(len(copies), 1)
        self.assertIn("--remove-destination", copies[0])


if __name__ == "__main__":
    unittest.main()
