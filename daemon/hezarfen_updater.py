#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Escalating Update Reminder & SHA-256 Verified Auto-Updater for Hezarfen Cast.

Checks GitHub `/releases/latest` (with ETag caching, opt-out via
`HEZARFEN_DISABLE_UPDATE_CHECK=1`, or toggleable in UI) and schedules
non-intrusive reminders using the backoff schedule:
  - Initial / unrejected: every 15 minutes (900s)
  - After 1st dismissal:  30 minutes (1800s)
  - After 2nd+ dismissal: 1 hour (3600s)

When triggered (via UI "Update", `hezarfen-cast --update`, or idle auto-update
for `user_install` setups), downloads the matching release package and
`SHA256SUMS.txt`, verifies SHA-256 with `hmac.compare_digest`, safely extracts
tarballs (rejecting path traversal / external symlinks), and upgrades cleanly.
"""

import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

REPO_SLUG = "yemredev/hezarfen-cast"
GITHUB_LATEST_API = f"https://api.github.com/repos/{REPO_SLUG}/releases/latest"
ALLOWED_RELEASE_PREFIXES = (
    f"https://github.com/{REPO_SLUG}/releases/",
    "https://github.com/jigerdev/hezarfen-cast/releases/",
)
ALLOWED_ASSET_PREFIXES = (
    f"https://github.com/{REPO_SLUG}/releases/download/",
    "https://github.com/jigerdev/hezarfen-cast/releases/download/",
)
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
    return any(u.startswith(p) for p in ALLOWED_RELEASE_PREFIXES)


def is_safe_asset_url(url):
    if not url or not isinstance(url, str):
        return False
    u = url.strip()
    if any(c.isspace() or ord(c) < 32 for c in u):
        return False
    return any(u.startswith(p) for p in ALLOWED_ASSET_PREFIXES)


def snooze_seconds_for_rejects(reject_count):
    idx = min(max(0, int(reject_count)), len(REMINDER_SCHEDULE_SECONDS) - 1)
    return REMINDER_SCHEDULE_SECONDS[idx]


def next_reject_snooze_minutes(reject_count):
    next_secs = snooze_seconds_for_rejects(max(0, int(reject_count)) + 1)
    return next_secs // 60


def detect_install_method(file_path=None):
    """Detect how Hezarfen Cast is installed: deb | rpm | user_install | git."""
    p = os.path.abspath(file_path or __file__)
    if p.startswith("/usr/lib/hezarfen-cast/"):
        if shutil.which("dpkg-query"):
            try:
                r = subprocess.run(
                    ["dpkg-query", "-W", "-f=${Status}", "hezarfen-cast"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=2.0,
                )
                if r.returncode == 0 and "installed" in r.stdout:
                    return "deb"
            except Exception:
                pass
        if shutil.which("rpm"):
            try:
                r = subprocess.run(
                    ["rpm", "-q", "hezarfen-cast"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=2.0,
                )
                if r.returncode == 0:
                    return "rpm"
            except Exception:
                pass
        return "deb" if shutil.which("apt-get") else "rpm"
    user_dir = os.path.abspath(os.path.expanduser("~/.local/share/hezarfen-cast"))
    if p.startswith(user_dir + os.sep):
        return "user_install"
    return "git"


def parse_sha256sums(text):
    """Parse standard sha256sum output (`<hex>  <filename>`) into {basename: lower_hex}."""
    out = {}
    for line in (text or "").splitlines():
        m = re.match(r"^\s*([0-9a-fA-F]{64})\s+\*?(.+?)\s*$", line)
        if m:
            digest = m.group(1).lower()
            fname = os.path.basename(m.group(2).strip())
            if fname:
                out[fname] = digest
    return out


def verify_file_sha256(path, expected_hex):
    if not expected_hex or not re.fullmatch(r"[0-9a-fA-F]{64}", str(expected_hex).strip()):
        return False
    h = hashlib.sha256()
    try:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                h.update(chunk)
    except Exception:
        return False
    return hmac.compare_digest(h.hexdigest().lower(), str(expected_hex).strip().lower())


def select_release_assets(assets, install_method):
    """Select (package_asset, sha256sums_asset) for the active install method."""
    if not isinstance(assets, list):
        return None, None
    sums_asset = None
    pkg_asset = None

    wanted_suffix = "-linux.tar.gz"
    if install_method == "deb":
        wanted_suffix = ".deb"
    elif install_method == "rpm":
        wanted_suffix = ".rpm"

    for a in assets:
        if not isinstance(a, dict):
            continue
        name = str(a.get("name", "") or "")
        url = str(a.get("browser_download_url", "") or "")
        if not is_safe_asset_url(url):
            continue
        if name == "SHA256SUMS.txt":
            sums_asset = a
        elif name.endswith(wanted_suffix) and pkg_asset is None:
            pkg_asset = a

    return pkg_asset, sums_asset


def safe_extract_tarball(tar_path, dest_dir):
    """Safely extract a `.tar.gz` rejecting path traversal and escaping links."""
    dest_real = os.path.realpath(dest_dir)
    with tarfile.open(tar_path, "r:gz") as tf:
        members = tf.getmembers()
        for m in members:
            if m.name.startswith("/") or ".." in m.name.split("/"):
                raise ValueError(f"Unsafe tar member path: {m.name}")
            target = os.path.realpath(os.path.join(dest_real, m.name))
            if target != dest_real and not target.startswith(dest_real + os.sep):
                raise ValueError(f"Tar member escapes destination: {m.name}")
            if m.issym() or m.islnk():
                link_base = os.path.dirname(target) if m.issym() else dest_real
                link_target = os.path.realpath(os.path.join(link_base, m.linkname))
                if link_target != dest_real and not link_target.startswith(dest_real + os.sep):
                    raise ValueError(f"Tar link escapes destination: {m.name} -> {m.linkname}")
        if sys.version_info >= (3, 12):
            tf.extractall(dest_real, members=members, filter="fully_trusted")
        else:
            tf.extractall(dest_real, members=members)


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
    """Manages update checks, 15m -> 30m -> 1h reminders, and SHA-256 verified upgrades."""

    def __init__(self, current_version, state_file=None, opener=None, install_method=None):
        self.lock = threading.RLock()
        self.current_version = str(current_version or "1.0.0").lstrip("v")
        self.state_file = state_file or UPDATE_STATE_FILE
        self.opener = opener or urllib.request.urlopen
        self.install_method = install_method or detect_install_method()
        self.state = self._load_state()
        self.update_status = ""
        self.update_error = ""
        self._installing = False

    def _default_state(self):
        return {
            "enabled": True,
            "auto_update": (self.install_method == "user_install"),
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
                    if "auto_update" in raw:
                        st["auto_update"] = bool(raw.get("auto_update"))
                    st["latest_version"] = str(raw.get("latest_version", "") or "")
                    url = str(raw.get("latest_url", "") or "")
                    st["latest_url"] = url if is_safe_release_url(url) else ""
                    st["reject_count"] = max(0, int(raw.get("reject_count", 0) or 0))
                    st["next_remind_ts"] = float(raw.get("next_remind_ts", 0.0) or 0.0)
                    st["last_check_ts"] = float(raw.get("last_check_ts", 0.0) or 0.0)
                    st["etag"] = str(raw.get("etag", "") or "")
        except Exception:
            pass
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

    def _fetch_latest_payload(self, use_etag=True):
        headers = {
            "User-Agent": f"hezarfen-cast/{self.current_version}",
            "Accept": "application/vnd.github+json",
        }
        if use_etag:
            with self.lock:
                etag = self.state.get("etag", "")
            if etag:
                headers["If-None-Match"] = etag
        req = urllib.request.Request(GITHUB_LATEST_API, headers=headers)
        with self.opener(req, timeout=8.0) as resp:
            status = getattr(resp, "status", 200)
            new_etag = ""
            if hasattr(resp, "headers") and resp.headers is not None:
                new_etag = str(resp.headers.get("ETag", "") or "")
            raw_body = resp.read(524288) if status == 200 else b""
            payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            return payload, new_etag

    def check_now(self, force=False, now=None):
        """Query GitHub latest release (using ETag) and return current update summary."""
        now = time.time() if now is None else float(now)
        if self.is_env_disabled():
            return self.get_state_fields()

        with self.lock:
            if not force and not self.should_check(now=now):
                return self.get_state_fields()

        try:
            payload, new_etag = self._fetch_latest_payload(use_etag=not force)
        except urllib.error.HTTPError as exc:
            with self.lock:
                self.state["last_check_ts"] = now
                self._save_state()
            return self.get_state_fields()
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
                html_url = ALLOWED_RELEASE_PREFIXES[0] + "latest"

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
        now = time.time() if now is None else float(now)
        with self.lock:
            self.state["next_remind_ts"] = now + 3600
            self._save_state()

    def set_enabled(self, enabled):
        with self.lock:
            self.state["enabled"] = bool(enabled)
            self._save_state()
            return bool(self.state["enabled"])

    def set_auto_update(self, enabled):
        with self.lock:
            self.state["auto_update"] = bool(enabled)
            self._save_state()
            return bool(self.state["auto_update"])

    def _download_to_file(self, url, dest_path, max_bytes=64 * 1024 * 1024):
        req = urllib.request.Request(
            url,
            headers={"User-Agent": f"hezarfen-cast/{self.current_version}"},
        )
        total = 0
        with self.opener(req, timeout=30.0) as resp, open(dest_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ValueError("Downloaded asset exceeds size limit")
                out.write(chunk)

    def install_update(self, on_status=None, is_cast_active=None, runner=None, schedule_restart=True):
        """Download, SHA-256 verify, and install the latest release cleanly."""
        if is_cast_active is not None and is_cast_active():
            return False, "Stop casting before updating"

        with self.lock:
            if self._installing:
                return False, "Update already in progress"
            self._installing = True
            self.update_status = "checking"
            self.update_error = ""

        def _set_st(st, err=""):
            with self.lock:
                self.update_status = st
                self.update_error = err
            if on_status:
                try:
                    on_status(st, err)
                except Exception:
                    pass

        run_fn = runner or subprocess.run
        tmp_dir = None
        try:
            _set_st("checking")
            payload, _etag = self._fetch_latest_payload(use_etag=False)
            if not isinstance(payload, dict) or payload.get("draft") or payload.get("prerelease"):
                _set_st("error", "No stable release found")
                return False, "No stable release found"

            tag = str(payload.get("tag_name", "") or "").strip()
            if not is_newer_version(tag, self.current_version):
                with self.lock:
                    self.state["latest_version"] = ""
                    self.state["latest_url"] = ""
                    self.state["reject_count"] = 0
                    self.state["next_remind_ts"] = 0.0
                    self._save_state()
                _set_st("done")
                return False, f"Already up to date (v{self.current_version})"

            pkg_asset, sums_asset = select_release_assets(payload.get("assets", []), self.install_method)
            if not pkg_asset or not sums_asset:
                _set_st("error", "Release package or SHA256SUMS.txt missing")
                return False, "Release package or SHA256SUMS.txt missing"

            pkg_name = os.path.basename(str(pkg_asset["name"]))
            pkg_url = str(pkg_asset["browser_download_url"])
            sums_url = str(sums_asset["browser_download_url"])

            _set_st("downloading")
            tmp_dir = tempfile.mkdtemp(prefix="hezarfen-update-")
            os.chmod(tmp_dir, 0o700)
            sums_path = os.path.join(tmp_dir, "SHA256SUMS.txt")
            pkg_path = os.path.join(tmp_dir, pkg_name)
            self._download_to_file(sums_url, sums_path, max_bytes=1048576)
            self._download_to_file(pkg_url, pkg_path)

            _set_st("verifying")
            with open(sums_path, "r", encoding="utf-8", errors="ignore") as f:
                sums_map = parse_sha256sums(f.read())
            expected_hex = sums_map.get(pkg_name, "")
            if not verify_file_sha256(pkg_path, expected_hex):
                _set_st("error", "SHA-256 verification failed")
                return False, "SHA-256 verification failed"

            if is_cast_active is not None and is_cast_active():
                _set_st("error", "Stop casting before updating")
                return False, "Stop casting before updating"

            _set_st("installing")
            if self.install_method in ("user_install", "git"):
                extract_dir = os.path.join(tmp_dir, "src")
                os.makedirs(extract_dir, mode=0o700, exist_ok=True)
                safe_extract_tarball(pkg_path, extract_dir)
                installer = None
                for root, _dirs, files in os.walk(extract_dir):
                    if "install.sh" in files:
                        installer = os.path.join(root, "install.sh")
                        break
                if not installer:
                    _set_st("error", "install.sh not found in release archive")
                    return False, "install.sh not found in release archive"
                cmd = ["bash", installer, "--skip-deps", "--no-start"]
                dock_unit = os.path.expanduser("~/.config/systemd/user/hezarfen-deepin-dock.service")
                if os.path.exists(dock_unit):
                    cmd.append("--deepin-dock")
                res = run_fn(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180.0)
            elif self.install_method == "deb":
                res = run_fn(
                    ["pkexec", "apt-get", "install", "-y", pkg_path],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180.0,
                )
            elif self.install_method == "rpm":
                res = run_fn(
                    ["pkexec", "dnf", "install", "-y", pkg_path],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=180.0,
                )
            else:
                _set_st("error", "Unsupported install method")
                return False, "Unsupported install method"

            if getattr(res, "returncode", 1) != 0:
                err_msg = (getattr(res, "stderr", "") or getattr(res, "stdout", "") or "Installer failed").strip()
                _set_st("error", err_msg[:180])
                return False, err_msg[:180]

            clean_ver = tag.lstrip("v")
            with self.lock:
                self.state["latest_version"] = ""
                self.state["latest_url"] = ""
                self.state["reject_count"] = 0
                self.state["next_remind_ts"] = 0.0
                self._save_state()

            _set_st("restarting")
            if schedule_restart and runner is None:
                try:
                    subprocess.Popen(
                        [
                            "bash", "-c",
                            "sleep 1.5; systemctl --user daemon-reload >/dev/null 2>&1 || true; "
                            "systemctl --user try-restart hezarfen-daemon.service hezarfen-tray.service hezarfen-deepin-dock.service >/dev/null 2>&1 || true",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                except Exception:
                    pass
            _set_st("done")
            return True, f"Updated to v{clean_ver}"
        except Exception as exc:
            _set_st("error", str(exc)[:180])
            return False, str(exc)[:180]
        finally:
            with self.lock:
                self._installing = False
            if tmp_dir and os.path.exists(tmp_dir):
                shutil.rmtree(tmp_dir, ignore_errors=True)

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
                "auto_update_enabled": bool(self.state.get("auto_update", self.install_method == "user_install")),
                "install_method": self.install_method,
                "update_status": self.update_status,
                "update_error": self.update_error,
            }
