#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Regression tests for WebRTC stutter: keyframe bursts must fit the UDP send buffer and the encoder VBV."""

import os
import socket
import sys
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(REPO_ROOT, "daemon")
if DAEMON_DIR not in sys.path:
    sys.path.insert(0, DAEMON_DIR)

import hezarfen_webrtc as wrtc  # noqa: E402


class WebRTCStutterTests(unittest.TestCase):
    def test_udp_send_buffer_grows_and_sockets_stay_open(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp, \
             socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp:
            udp.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
            udp_before = udp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
            tcp_before = tcp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF)
            fds_before = len(os.listdir("/proc/self/fd"))
            wrtc._enlarge_udp_send_buffers()
            self.assertEqual(len(os.listdir("/proc/self/fd")), fds_before)
            self.assertGreater(udp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF), udp_before)
            self.assertEqual(tcp.getsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF), tcp_before)
            udp.bind(("127.0.0.1", 0))

    def test_x264_vbv_matches_quality_cpb(self):
        with mock.patch.object(wrtc, "GST_ENCODER_NAME", "x264enc"):
            sess = wrtc.WebRTCSession("s", "192.168.1.50", mock.MagicMock())
            pipe = sess.build_pipeline_str({"x": 0, "y": 0, "w": 1920, "h": 1080}, "1080p30", False, "")
        self.assertIn("vbv-buf-capacity=300 ", pipe)


if __name__ == "__main__":
    unittest.main()
