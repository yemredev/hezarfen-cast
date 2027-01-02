#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unit tests for v1.1.0 features: Virtual 2nd Display, Update Reminders, VERSION."""

import io
import json
import os
import stat
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAEMON_DIR = os.path.join(REPO_ROOT, "daemon")
UI_DIR = os.path.join(REPO_ROOT, "ui")
for p in (DAEMON_DIR, UI_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

import hezarfen_virtual_display as vd  # noqa: E402
import hezarfen_updater as upd  # noqa: E402


SAMPLE_XRANDR = """\
Screen 0: minimum 320 x 200, current 1920 x 1200, maximum 16384 x 16384
eDP connected primary 1920x1200+0+0 (normal left inverted right x axis y axis) 344mm x 215mm
   1920x1200    120.00*+
HDMI-A-0 disconnected (normal left inverted right x axis y axis)
DisplayPort-0 disconnected (normal left inverted right x axis y axis)
DisplayPort-1 disconnected (normal left inverted right x axis y axis)
"""


class _FakeResp:
    def __init__(self, payload, status=200, etag='"etag-1"'):
        self._data = json.dumps(payload).encode("utf-8")
        self.status = status
        self.headers = {"ETag": etag}

    def read(self, _n=-1):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class VirtualDisplayTests(unittest.TestCase):
    def test_parse_xrandr_state_candidates_and_next_pos(self):
        parsed = vd.parse_xrandr_state(SAMPLE_XRANDR)
        self.assertEqual(parsed["max_w"], 16384)
        self.assertEqual(len(parsed["active"]), 1)
        self.assertEqual(parsed["candidates"][0], "DisplayPort-1")
        self.assertIn("HDMI-A-0", parsed["candidates"])
        self.assertEqual(parsed["next_pos"](1920, 1080), (1920, 0))

    def test_parse_active_monitor_rect(self):
        lm = (
            "Monitors: 2\n"
            " 0: +*eDP 1920/344x1200/215+0+0  eDP\n"
            " 1: +DisplayPort-1 1920/508x1080/285+1920+0  DisplayPort-1\n"
        )
        self.assertEqual(vd.parse_active_monitor_rect(lm, "DisplayPort-1"), (1920, 0, 1920, 1080))
        self.assertIsNone(vd.parse_active_monitor_rect(lm, "HDMI-A-0"))

    def test_tier1_xrandr_activation_and_deactivate(self):
        with tempfile.TemporaryDirectory() as tmpd:
            st_file = os.path.join(tmpd, "vdisp.json")
            mgr = vd.VirtualDisplayManager(state_file=st_file)

            def fake_check_output(cmd, **_kw):
                if cmd[:2] == ["xrandr", "--query"]:
                    return SAMPLE_XRANDR
                if cmd[:2] == ["xrandr", "--listmonitors"]:
                    return "Monitors: 2\n 0: +*eDP 1920/344x1200/215+0+0  eDP\n 1: +DisplayPort-1 1920/508x1080/285+1920+0  DisplayPort-1\n"
                if cmd[0] == "cvt":
                    return 'Modeline "1920x1080_60.00" 173.00 1920 2048 2248 2572 1080 1083 1088 1120 -hsync +vsync\n'
                return ""

            ok_res = mock.MagicMock(returncode=0)
            desktop = mock.MagicMock()
            desktop.poll.return_value = None
            with mock.patch.object(vd.subprocess, "check_output", side_effect=fake_check_output), \
                 mock.patch.object(vd.subprocess, "run", return_value=ok_res), \
                 mock.patch.object(vd.subprocess, "Popen", return_value=desktop) as popen, \
                 mock.patch.object(vd.time, "sleep", return_value=None):
                res = mgr.activate(1920, 1080, 60)

            self.assertEqual(res["backend"], "xrandr")
            self.assertEqual(res["output"], "DisplayPort-1")
            self.assertEqual((res["x"], res["y"], res["width"], res["height"]), (1920, 0, 1920, 1080))
            self.assertTrue(os.path.exists(st_file))
            self.assertEqual(stat.S_IMODE(os.stat(st_file).st_mode), 0o600)
            # The new monitor gets a wallpaper; without it the TV shows plain black.
            helper = popen.call_args.args[0][2]
            self.assertIn("pos = (1920, 0)", helper)
            compile(helper, "helper", "exec")

            def fake_run(*_a, **_kw):
                desktop.terminate.assert_called_once()  # closed before its monitor goes away
                return ok_res

            with mock.patch.object(vd.subprocess, "run", side_effect=fake_run) as run_mock:
                mgr.deactivate()
            self.assertFalse(os.path.exists(st_file))
            cmds = [c.args[0] for c in run_mock.call_args_list]
            self.assertTrue(any("--off" in c for c in cmds))
            self.assertTrue(any("--rmmode" in c for c in cmds))

    def test_painter_overlap(self):
        from hezarfen_extend_painter import overlaps

        area = (1920, 0, 1920, 1080)
        self.assertTrue(overlaps(area, (1900, 100, 50, 50)))
        self.assertFalse(overlaps(area, (0, 0, 1920, 1080)))  # only touches the edge
        self.assertFalse(overlaps(area, (2000, 1080, 50, 50)))

    def test_maximize_on_virtual_monitor(self):
        from hezarfen_extend_windows import centered, maximize_target

        area, normal = (1920, 0, 1920, 1080), (2300, 300, 700, 450)
        self.assertEqual(maximize_target(area, normal, None), area)
        self.assertEqual(maximize_target(area, normal, (2000, 0, 50, 50)), area)
        self.assertEqual(maximize_target(area, area, normal), normal)  # second click restores
        self.assertEqual(maximize_target(area, area, None), area)
        self.assertEqual(centered(area, (0, 0, 2560, 540)), (1920, 270, 1920, 540))

    def test_drop_position(self):
        area = (1920, 0, 1920, 1080)
        start, clamped = (100, 100, 700, 400), (1220, 200, 700, 400)
        drop = vd.drop_position
        self.assertEqual(drop(area, start, clamped, (2500, 300), (50, 10)), (2450, 290))
        self.assertEqual(drop(area, start, clamped, (3800, 1070), (50, 10)), (3140, 680))  # kept fully visible
        self.assertEqual(drop(area, (0, 0, 1920, 1200), clamped, (2500, 300), (1500, 10)), (1920, 290))  # was maximized
        self.assertIsNone(drop(area, start, clamped, (1500, 300), (50, 10)))  # dropped on a real monitor
        self.assertIsNone(drop(area, start, start, (2500, 300), (50, 10)))  # not moved, e.g. selecting text
        self.assertIsNone(drop(area, (2000, 100, 700, 400), (2100, 100, 600, 400), (2100, 300), (0, 200)))  # resized

    def test_tier1_rejected_falls_back_to_visible_canvas(self):
        with tempfile.TemporaryDirectory() as tmpd:
            st_file = os.path.join(tmpd, "vdisp.json")
            mgr = vd.VirtualDisplayManager(state_file=st_file)

            def fake_check_output(cmd, **_kw):
                if cmd[:2] == ["xrandr", "--query"]:
                    return SAMPLE_XRANDR
                if cmd[:2] == ["xrandr", "--listmonitors"]:
                    # Driver rejected disconnected output: only eDP active
                    return "Monitors: 1\n 0: +*eDP 1920/344x1200/215+0+0  eDP\n"
                if cmd[:2] == ["xdotool", "search"]:
                    return "1234567\n"
                if cmd[:2] == ["xwininfo", "-id"]:
                    return (
                        f"  Absolute upper-left X:  {canvas_x}\n  Absolute upper-left Y:  40\n"
                        "  Width: 1382\n  Height: 777\n  Map State: IsViewable\n"
                    )
                if cmd[:2] == ["xwininfo", "-root"]:
                    return "  Width: 1920\n  Height: 1200\n"
                return ""

            canvas_x = 100
            fake_proc = mock.MagicMock()
            fake_proc.poll.return_value = None
            with mock.patch.object(vd.subprocess, "check_output", side_effect=fake_check_output), \
                 mock.patch.object(vd.subprocess, "run", return_value=mock.MagicMock(returncode=0)), \
                 mock.patch.object(vd.subprocess, "Popen", return_value=fake_proc), \
                 mock.patch.object(vd.time, "sleep", return_value=None):
                res = mgr.activate(1920, 1080, 60)
                canvas_x = 1000  # the user moved it partly off the screen
                moved = mgr.activate(1920, 1080, 60)

            self.assertEqual(res["backend"], "canvas")
            # The screen area is captured, not the window: otherwise windows placed on it are missing.
            self.assertEqual(res["window_id"], "")
            self.assertEqual([res[k] for k in ("x", "y", "width", "height")], [100, 40, 1382, 776])
            self.assertEqual([moved[k] for k in ("x", "y", "width", "height")], [1000, 40, 920, 776])
            self.assertFalse(os.path.exists(st_file))

            with mock.patch.object(vd.subprocess, "run", return_value=mock.MagicMock(returncode=0)):
                mgr.deactivate()
            fake_proc.terminate.assert_called_once()


class UpdaterTests(unittest.TestCase):
    def test_semver_and_safe_url(self):
        self.assertTrue(upd.is_newer_version("v1.2.0", "1.1.0"))
        self.assertFalse(upd.is_newer_version("v1.1.0", "1.1.0"))
        self.assertTrue(upd.is_safe_release_url("https://github.com/jigerdev/hezarfen-cast/releases/tag/v1.2.0"))
        self.assertFalse(upd.is_safe_release_url("https://evil.example/releases/tag/v1.2.0"))
        self.assertFalse(upd.is_safe_release_url("javascript:alert(1)"))

    def test_escalating_schedule_15m_30m_1h(self):
        with tempfile.TemporaryDirectory() as tmpd:
            st_file = os.path.join(tmpd, "update_state.json")

            def fake_open(_req, timeout=5.0):
                return _FakeResp({
                    "tag_name": "v1.2.0",
                    "html_url": "https://github.com/jigerdev/hezarfen-cast/releases/tag/v1.2.0",
                    "draft": False,
                    "prerelease": False,
                })

            with mock.patch.dict(os.environ, {"HEZARFEN_DISABLE_UPDATE_CHECK": ""}):
                mgr = upd.UpdateReminderManager("1.1.0", state_file=st_file, opener=fake_open)
                t0 = 10000.0
                fields = mgr.check_now(force=True, now=t0)
                self.assertTrue(fields["update_available"])
                self.assertEqual(fields["update_version"], "1.2.0")
                self.assertEqual(stat.S_IMODE(os.stat(st_file).st_mode), 0o600)

                # Initial reminder is due immediately, then repeats every 15m (900s) if not dismissed
                self.assertTrue(mgr.is_reminder_due(now=t0))
                mins = mgr.mark_notified(now=t0)
                self.assertEqual(mins, 15)
                self.assertFalse(mgr.is_reminder_due(now=t0 + 899))
                self.assertTrue(mgr.is_reminder_due(now=t0 + 900))

                # 1st dismissal -> 30 minutes (1800s)
                d1 = mgr.dismiss(now=t0 + 900)
                self.assertEqual(d1, 30)
                self.assertFalse(mgr.is_reminder_due(now=t0 + 900 + 1799))
                self.assertTrue(mgr.is_reminder_due(now=t0 + 900 + 1800))

                # 2nd dismissal -> 1 hour (3600s), and stays at 1h
                d2 = mgr.dismiss(now=t0 + 2700)
                self.assertEqual(d2, 60)
                self.assertFalse(mgr.is_reminder_due(now=t0 + 2700 + 3599))
                self.assertTrue(mgr.is_reminder_due(now=t0 + 2700 + 3600))

                d3 = mgr.dismiss(now=t0 + 6300)
                self.assertEqual(d3, 60)

    def test_ignores_draft_and_handles_304(self):
        with tempfile.TemporaryDirectory() as tmpd:
            st_file = os.path.join(tmpd, "update_state.json")

            def fake_304(_req, timeout=5.0):
                raise urllib.error.HTTPError(
                    url=upd.GITHUB_LATEST_API,
                    code=304,
                    msg="Not Modified",
                    hdrs=None,
                    fp=io.BytesIO(b""),
                )

            with mock.patch.dict(os.environ, {"HEZARFEN_DISABLE_UPDATE_CHECK": ""}):
                mgr = upd.UpdateReminderManager("1.1.0", state_file=st_file, opener=fake_304)
                res = mgr.check_now(force=True, now=5000.0)
                self.assertFalse(res["update_available"])


class VersionSingleSourceTests(unittest.TestCase):
    def test_version_file_matches_daemon(self):
        with open(os.path.join(REPO_ROOT, "VERSION"), "r", encoding="utf-8") as f:
            ver = f.read().strip()
        self.assertRegex(ver, r"^\d+\.\d+\.\d+$")
        with open(os.path.join(DAEMON_DIR, "hezarfen_daemon.py"), "r", encoding="utf-8") as f:
            src = f.read()
        self.assertNotIn('"appVersion": "1.0.0"', src)


if __name__ == "__main__":
    unittest.main()
