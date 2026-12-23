#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Escalating Update Reminder Manager for Hezarfen Cast.

Checks GitHub `/releases/latest` (with ETag caching, opt-out via
`HEZARFEN_DISABLE_UPDATE_CHECK=1`, or toggleable in UI) and schedules
non-intrusive reminders using the exact user-requested backoff schedule:
  - Initial / unrejected: every 15 minutes (900s)
  - After 1st dismissal:  30 minutes (1800s)
  - After 2nd+ dismissal: 1 hour (3600s)
"""

import json
import os
import re
import tempfile
import threading
import time
import urllib.error
import urllib.request

GITHUB_LATEST_API = "https://api.github.com/repos/jigerdev/hezarfen-cast/releases/latest"
ALLOWED_RELEASE_URL_PREFIX = "https://github.com/jigerdev/hezarfen-cast/releases/"
UPDATE_STATE_FILE = os.path.expanduser("~/.config/hezarfen-cast/update_state.json")

# 15m -> 1st reject: 30m -> 2nd+ reject: 1h
REMINDER_SCHEDULE_SECONDS = (15 * 60, 30 * 60, 60 * 60)
CHECK_INTERVAL_SECONDS = 15 * 60


def parse_semver(ver):
    if not ver:
        return None
    m = re.match(r"^\s*v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", str(ver).strip())
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def is_newer_version(latest, current):
    lt = parse_semver(latest)
    ct = parse_semver(current)
    if lt is None or ct is None:
        return False
    return lt > ct


def is_safe_release_url(url):
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if any(c.isspace() or ord(c) < 32 for c in u):
        return False
    return u.startswith(ALLOWED_RELEASE_URL_PREFIX)


def snooze_seconds_for_rejects(reject_count):
    idx = min(max(0, int(reject_count)), len(REMINDER_SCHEDULE_SECONDS) - 1)
    return REMINDER_SCHEDULE_SECONDS[idx]


def next_reject_snooze_minutes(reject_count):
    next_secs = snooze_seconds_for_rejects(max(0, int(reject_count)) + 1)
    return next_secs // 60


def _atomic_save_json(path, data):
    tmp_path = None
    try:
        parent = os.path.dirname(path)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp-upd-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
        except Exception:
            try:
                os.close(fd)
            except Exception:
                pass
            raise
        os.replace(tmp_path, path)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


class UpdateReminderManager:
    """Manages update checks and 15m -> 30m -> 1h reminder scheduling."""

    def __init__(self, current_version, state_file=None, opener=None):
        self.lock = threading.RLock()
        self.current_version = str(current_version or "1.0.0").lstrip("v")
        self.state_file = state_file or UPDATE_STATE_FILE
        self.opener = opener or urllib.request.urlopen
        self.state = self._load_state()

    def _default_state(self):
        return {
            "enabled": True,
            "latest_version": "",
            "latest_url": "",
            "reject_count": 0,
            "next_remind_ts": 0.0,
            "last_check_ts": 0.0,
            "etag": "",
        }

    def _load_state(self):
        st = self._default_state()
        try:
            if os.path.exists(self.state_file):
                with open(self.state_file, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    st["enabled"] = bool(raw.get("enabled", True))
                    st["latest_version"] = str(raw.get("latest_version", "") or "")
                    url = str(raw.get("latest_url", "") or "")
                    st["latest_url"] = url if is_safe_release_url(url) else ""
                    st["reject_count"] = max(0, int(raw.get("reject_count", 0) or 0))
                    st["next_remind_ts"] = float(raw.get("next_remind_ts", 0.0) or 0.0)
                    st["last_check_ts"] = float(raw.get("last_check_ts", 0.0) or 0.0)
                    st["etag"] = str(raw.get("etag", "") or "")
        except Exception:
            pass
        # Clear stale update state if user already upgraded to >= latest_version
        if st["latest_version"] and not is_newer_version(st["latest_version"], self.current_version):
            st["latest_version"] = ""
            st["latest_url"] = ""
            st["reject_count"] = 0
            st["next_remind_ts"] = 0.0
        return st

    def _save_state(self):
        _atomic_save_json(self.state_file, dict(self.state))

    @staticmethod
    def is_env_disabled():
        return os.environ.get("HEZARFEN_DISABLE_UPDATE_CHECK", "").strip() in ("1", "true", "yes")

    def should_check(self, now=None):
        if self.is_env_disabled():
            return False
        now = time.time() if now is None else float(now)
        with self.lock:
            if not self.state.get("enabled", True):
                return False
            return (now - float(self.state.get("last_check_ts", 0.0))) >= CHECK_INTERVAL_SECONDS

    def check_now(self, force=False, now=None):
        """Query GitHub latest release (using ETag) and return current update summary."""
        now = time.time() if now is None else float(now)
        if self.is_env_disabled():
            return self.get_state_fields()

        with self.lock:
            if not force and not self.should_check(now=now):
                return self.get_state_fields()
            etag = self.state.get("etag", "")

        headers = {
            "User-Agent": f"hezarfen-cast/{self.current_version}",
            "Accept": "application/vnd.github+json",
        }
        if etag:
            headers["If-None-Match"] = etag

        req = urllib.request.Request(GITHUB_LATEST_API, headers=headers)
        try:
            with self.opener(req, timeout=5.0) as resp:
                status = getattr(resp, "status", 200)
                new_etag = ""
                if hasattr(resp, "headers") and resp.headers is not None:
                    new_etag = str(resp.headers.get("ETag", "") or "")
                raw_body = resp.read(262144) if status == 200 else b""
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                with self.lock:
                    self.state["last_check_ts"] = now
                    self._save_state()
                return self.get_state_fields()
            with self.lock:
                self.state["last_check_ts"] = now
                self._save_state()
            return self.get_state_fields()
        except Exception:
            with self.lock:
                self.state["last_check_ts"] = now
                self._save_state()
            return self.get_state_fields()

        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except Exception:
            with self.lock:
                self.state["last_check_ts"] = now
                self._save_state()
            return self.get_state_fields()

        with self.lock:
            self.state["last_check_ts"] = now
            if new_etag:
                self.state["etag"] = new_etag

            if not isinstance(payload, dict) or payload.get("draft") or payload.get("prerelease"):
                self._save_state()
                return self.get_state_fields()

            tag = str(payload.get("tag_name", "") or "").strip()
            html_url = str(payload.get("html_url", "") or "").strip()
            if not is_safe_release_url(html_url):
                html_url = ALLOWED_RELEASE_URL_PREFIX + "latest"

            if is_newer_version(tag, self.current_version):
                clean_ver = tag.lstrip("v")
                if clean_ver != self.state.get("latest_version"):
                    self.state["latest_version"] = clean_ver
                    self.state["latest_url"] = html_url
                    self.state["reject_count"] = 0
                    self.state["next_remind_ts"] = now
                else:
                    self.state["latest_url"] = html_url
            else:
                self.state["latest_version"] = ""
                self.state["latest_url"] = ""
                self.state["reject_count"] = 0
                self.state["next_remind_ts"] = 0.0

            self._save_state()
            return self.get_state_fields()

    def is_reminder_due(self, now=None):
        if self.is_env_disabled():
            return False
        now = time.time() if now is None else float(now)
        with self.lock:
            if not self.state.get("enabled", True):
                return False
            lv = self.state.get("latest_version", "")
            if not lv or not is_newer_version(lv, self.current_version):
                return False
            return now >= float(self.state.get("next_remind_ts", 0.0))

    def mark_notified(self, now=None):
        """Schedule the next reminder after showing one (15m if never rejected)."""
        now = time.time() if now is None else float(now)
        with self.lock:
            secs = snooze_seconds_for_rejects(self.state.get("reject_count", 0))
            self.state["next_remind_ts"] = now + secs
            self._save_state()
            return secs // 60

    def dismiss(self, now=None):
        """User rejected/dismissed the reminder: 1st reject -> 30m, 2nd+ -> 1h."""
        now = time.time() if now is None else float(now)
        with self.lock:
            self.state["reject_count"] = int(self.state.get("reject_count", 0)) + 1
            secs = snooze_seconds_for_rejects(self.state["reject_count"])
            self.state["next_remind_ts"] = now + secs
            self._save_state()
            return secs // 60

    def mark_update_opened(self, now=None):
        """User clicked Update; pause reminders for 1 hour while they upgrade."""
        now = time.time() if now is None else float(now)
        with self.lock:
            self.state["next_remind_ts"] = now + 3600
            self._save_state()

    def set_enabled(self, enabled):
        with self.lock:
            self.state["enabled"] = bool(enabled)
            self._save_state()
            return bool(self.state["enabled"])

    def get_state_fields(self):
        with self.lock:
            lv = self.state.get("latest_version", "")
            avail = bool(lv and is_newer_version(lv, self.current_version))
            url = self.state.get("latest_url", "") if avail else ""
            rc = int(self.state.get("reject_count", 0)) if avail else 0
            return {
                "update_available": avail,
                "update_version": lv if avail else "",
                "update_url": url,
                "update_reject_count": rc,
                "update_next_snooze_min": next_reject_snooze_minutes(rc) if avail else 30,
                "update_reminders_enabled": bool(self.state.get("enabled", True)),
            }
