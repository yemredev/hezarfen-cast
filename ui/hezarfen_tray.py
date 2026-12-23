#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: GPL-3.0-or-later
"""
Hezarfen Cast - Universal Linux System Tray & Control Window (GTK3).

Works across GNOME, KDE Plasma, XFCE, Cinnamon, MATE, Sway/Waybar, Hyprland,
and Deepin via AyatanaAppIndicator3 / AppIndicator3 / Gtk.StatusIcon, or as a
pinned standalone launcher window (`hezarfen-cast --window`).
"""

import os
import sys
import json
import time
import signal
import tempfile
import argparse
import webbrowser
import subprocess

import dbus
import dbus.service
import dbus.mainloop.glib
import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GdkPixbuf, GLib

INDICATOR_LIB = None
try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as AppIndicator
    INDICATOR_LIB = "ayatana"
except Exception:
    try:
        gi.require_version("AppIndicator3", "0.1")
        from gi.repository import AppIndicator3 as AppIndicator
        INDICATOR_LIB = "appindicator"
    except Exception:
        AppIndicator = None

DBUS_SERVICE = "org.hezarfen.Cast1"
DBUS_PATH = "/org/hezarfen/Cast1"
DBUS_IFACE = "org.hezarfen.Cast1"
TRAY_DBUS_SERVICE = "org.hezarfen.CastTray1"
TRAY_DBUS_PATH = "/org/hezarfen/CastTray1"
TRAY_DBUS_IFACE = "org.hezarfen.CastTray1"

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
ASSETS_DIR = os.path.join(ROOT_DIR, "assets")
ICONS_DIR = os.path.join(ASSETS_DIR, "icons")
DAEMON_SCRIPT = os.path.join(ROOT_DIR, "daemon", "hezarfen_daemon.py")
SETTINGS_FILE = os.path.expanduser("~/.config/hezarfen-cast/settings.json")
RELEASES_URL = "https://github.com/yemredev/hezarfen-cast/releases"


def get_app_version():
    for candidate in (
        os.path.join(ROOT_DIR, "VERSION"),
        "/usr/lib/hezarfen-cast/VERSION",
    ):
        try:
            if os.path.exists(candidate):
                with open(candidate, "r", encoding="utf-8") as f:
                    v = f.read().strip().lstrip("v")
                    if v:
                        return v
        except Exception:
            pass
    return "1.1.0"


APP_VERSION = get_app_version()

ICON_STYLES = [
    ("hezarfen", "Hezarfen Badge (Default)"),
    ("minimal", "Minimal Monochrome"),
    ("wing", "Hezarfen Wing"),
    ("classic", "Classic Monitor"),
]

ENGINES = [
    ("auto", "Auto (Best Engine)"),
    ("webos", "LG webOS (WebRTC)"),
    ("chromecast", "Android TV / Chromecast"),
    ("miracast", "Miracast Wi-Fi Direct"),
    ("dlna", "DLNA / UPnP"),
    ("tizen", "Samsung Tizen"),
    ("airplay", "AirPlay (HLS)"),
    ("webreceiver", "Web Receiver"),
]

QUALITIES = [
    ("1080p60", "1080p 60 FPS"),
    ("1080p30", "1080p 30 FPS"),
    ("720p60", "720p 60 FPS"),
]

CSS = b"""
window.hezarfen-win {
    background-color: #181b22;
    color: #f3f5f8;
}
.card {
    background-color: rgba(255, 255, 255, 0.06);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 12px;
    padding: 10px 12px;
}
.title-lbl {
    font-size: 14px;
    font-weight: 700;
    color: #ffffff;
}
.sub-lbl {
    font-size: 11px;
    color: rgba(243, 245, 248, 0.65);
}
.section-lbl {
    font-size: 12px;
    font-weight: 600;
    color: rgba(243, 245, 248, 0.85);
}
button.primary-btn {
    background-image: none;
    background-color: #0081ff;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    font-weight: 600;
    padding: 5px 12px;
}
button.primary-btn:hover {
    background-color: #1c92ff;
}
button.danger-btn {
    background-image: none;
    background-color: #e74c3c;
    color: #ffffff;
    border: none;
    border-radius: 8px;
    font-weight: 600;
    padding: 5px 12px;
}
button.danger-btn:hover {
    background-color: #ff5d4c;
}
button.device-btn {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.05);
    border: 1px solid rgba(255, 255, 255, 0.07);
    border-radius: 10px;
    padding: 8px 10px;
}
button.device-btn:hover {
    background-color: rgba(255, 255, 255, 0.11);
}
button.device-casting {
    background-image: none;
    background-color: rgba(46, 204, 113, 0.18);
    border: 1px solid rgba(46, 204, 113, 0.55);
}
button.device-connecting {
    background-image: none;
    background-color: rgba(0, 129, 255, 0.18);
    border: 1px solid rgba(0, 129, 255, 0.55);
}
button.subtle-btn {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.09);
    color: #f3f5f8;
    border: none;
    border-radius: 7px;
    padding: 4px 10px;
}
button.subtle-btn:hover {
    background-color: #0081ff;
    color: #ffffff;
}
.update-card {
    background-color: rgba(0, 129, 255, 0.16);
    border: 1px solid rgba(0, 129, 255, 0.45);
    border-radius: 10px;
    padding: 8px 10px;
}
button.mode-btn {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.06);
    color: rgba(243, 245, 248, 0.85);
    border: 1px solid rgba(255, 255, 255, 0.09);
    border-radius: 8px;
    padding: 5px 8px;
    font-weight: 600;
}
button.mode-active {
    background-image: none;
    background-color: rgba(0, 129, 255, 0.25);
    color: #ffffff;
    border: 1px solid #0081ff;
}
entry, combobox button.combo {
    background-image: none;
    background-color: rgba(255, 255, 255, 0.08);
    color: #f3f5f8;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 7px;
}
"""


def _load_settings():
    try:
        if os.path.exists(SETTINGS_FILE):
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def _save_settings(data):
    tmp_path = None
    try:
        parent = os.path.dirname(SETTINGS_FILE)
        os.makedirs(parent, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=parent, prefix=".tmp-")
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
        os.replace(tmp_path, SETTINGS_FILE)
    except Exception:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


def _resolve_icon(name, fallback_filename):
    local_path = os.path.join(ASSETS_DIR, fallback_filename)
    if os.path.exists(local_path):
        return local_path
    return name


def _resolve_tray_icon(style, active=False):
    valid = {k for k, _ in ICON_STYLES}
    st = style if style in valid else "hezarfen"
    suffix = "-active" if active else ""
    fname = f"tray-{st}{suffix}.svg"
    local_path = os.path.join(ICONS_DIR, fname)
    if os.path.exists(local_path):
        return local_path
    return f"hezarfen-cast-tray-{st}{suffix}"


class HezarfenTrayApp:
    def __init__(self, show_window=False, icon_style_override=None):
        dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
        self.bus = dbus.SessionBus()
        self.iface = None
        self.state = {}
        self.devices = []
        self.monitors = []
        self._extend_mode = False
        self._update_url = ""
        self._updating_ui = False
        self.stream_url = "http://127.0.0.1:8989"
        self.settings = _load_settings()
        self.icon_style = icon_style_override or self.settings.get("tray_icon", "hezarfen")
        if self.icon_style not in {k for k, _ in ICON_STYLES}:
            self.icon_style = "hezarfen"
        if icon_style_override:
            self.settings["tray_icon"] = self.icon_style
            _save_settings(self.settings)

        self._apply_css()
        self._ensure_daemon()
        self._connect_dbus()
        self._build_window()
        self._build_tray()

        self.refresh_all()
        GLib.timeout_add_seconds(5, self._poll_state)

        if show_window or (self.indicator is None and self.status_icon is None):
            self.show_control_window()

    def _apply_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        screen = Gdk.Screen.get_default()
        if screen:
            Gtk.StyleContext.add_provider_for_screen(
                screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def _ensure_daemon(self):
        try:
            self.bus.get_object(DBUS_SERVICE, DBUS_PATH)
            return
        except Exception:
            pass
        if os.path.exists(DAEMON_SCRIPT):
            subprocess.Popen(
                [sys.executable, DAEMON_SCRIPT],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            for _ in range(25):
                time.sleep(0.15)
                try:
                    self.bus.get_object(DBUS_SERVICE, DBUS_PATH)
                    return
                except Exception:
                    pass

    def _connect_dbus(self):
        try:
            obj = self.bus.get_object(DBUS_SERVICE, DBUS_PATH)
            self.iface = dbus.Interface(obj, DBUS_IFACE)
            self.bus.add_signal_receiver(
                self._on_state_changed,
                signal_name="StateChanged",
                dbus_interface=DBUS_IFACE,
                bus_name=DBUS_SERVICE,
                path=DBUS_PATH,
            )
            self.bus.add_signal_receiver(
                self._on_devices_changed,
                signal_name="DevicesChanged",
                dbus_interface=DBUS_IFACE,
                bus_name=DBUS_SERVICE,
                path=DBUS_PATH,
            )
        except Exception:
            self.iface = None

    def _build_tray(self):
        self.indicator = None
        self.status_icon = None
        idle_icon = _resolve_tray_icon(self.icon_style, active=False)

        self.tray_menu = Gtk.Menu()
        self.mi_open = Gtk.MenuItem(label="Open Hezarfen Cast")
        self.mi_open.connect("activate", lambda *_: self.show_control_window())
        self.tray_menu.append(self.mi_open)

        self.mi_scan = Gtk.MenuItem(label="Scan TVs & Receivers")
        self.mi_scan.connect("activate", lambda *_: self._trigger_scan())
        self.tray_menu.append(self.mi_scan)

        self.mi_web = Gtk.MenuItem(label="Open Web Receiver")
        self.mi_web.connect("activate", lambda *_: webbrowser.open(self.stream_url))
        self.tray_menu.append(self.mi_web)

        self.mi_stop = Gtk.MenuItem(label="Stop Casting")
        self.mi_stop.connect("activate", lambda *_: self._stop_cast())
        self.mi_stop.set_no_show_all(True)
        self.mi_stop.hide()
        self.tray_menu.append(self.mi_stop)

        # Submenu to switch tray icon style anytime from right-click menu
        mi_icons = Gtk.MenuItem(label="Tray Icon Style")
        sub_icons = Gtk.Menu()
        for style_id, style_lbl in ICON_STYLES:
            item = Gtk.MenuItem(label=style_lbl)
            item.connect("activate", lambda _w, sid=style_id: self._set_icon_style(sid))
            sub_icons.append(item)
        mi_icons.set_submenu(sub_icons)
        self.tray_menu.append(mi_icons)

        self.tray_menu.append(Gtk.SeparatorMenuItem())
        mi_chk_upd = Gtk.MenuItem(label="Check for Updates...")
        mi_chk_upd.connect("activate", lambda *_: self._check_updates_manual())
        self.tray_menu.append(mi_chk_upd)

        self.mi_upd_rem = Gtk.CheckMenuItem(label="Update Reminders (15m / 30m / 1h)")
        self.mi_upd_rem.set_active(True)
        self.mi_upd_rem.connect("toggled", self._on_toggle_update_reminders)
        self.tray_menu.append(self.mi_upd_rem)

        self.mi_auto_upd = Gtk.CheckMenuItem(label="Auto-Update When Idle")
        self.mi_auto_upd.set_active(True)
        self.mi_auto_upd.connect("toggled", self._on_toggle_auto_update)
        self.tray_menu.append(self.mi_auto_upd)

        mi_ver = Gtk.MenuItem(label=f"Version v{APP_VERSION} • Releases")
        mi_ver.connect("activate", lambda *_: webbrowser.open(RELEASES_URL))
        self.tray_menu.append(mi_ver)

        self.tray_menu.append(Gtk.SeparatorMenuItem())
        mi_quit = Gtk.MenuItem(label="Quit Tray")
        mi_quit.connect("activate", lambda *_: Gtk.main_quit())
        self.tray_menu.append(mi_quit)
        self.tray_menu.show_all()

        if AppIndicator is not None:
            self.indicator = AppIndicator.Indicator.new(
                "hezarfen-cast",
                idle_icon,
                AppIndicator.IndicatorCategory.APPLICATION_STATUS,
            )
            self.indicator.set_status(AppIndicator.IndicatorStatus.ACTIVE)
            self.indicator.set_title("Hezarfen Cast")
            self.indicator.set_menu(self.tray_menu)
        else:
            try:
                self.status_icon = Gtk.StatusIcon.new_from_file(idle_icon)
                self.status_icon.set_tooltip_text("Hezarfen Cast")
                self.status_icon.connect("activate", lambda *_: self.toggle_control_window())
                self.status_icon.connect("popup-menu", self._on_status_popup)
            except Exception:
                self.status_icon = None

    def _on_status_popup(self, icon, button, activate_time):
        self.tray_menu.popup(None, None, None, icon, button, activate_time)

    def _build_window(self):
        self.win = Gtk.Window(title="Hezarfen Cast")
        self.win.get_style_context().add_class("hezarfen-win")
        self.win.set_default_size(380, 560)
        self.win.set_resizable(False)
        self.win.set_position(Gtk.WindowPosition.CENTER)
        icon_file = _resolve_icon("hezarfen-cast", "hezarfen-cast.svg")
        if os.path.exists(icon_file):
            try:
                self.win.set_icon_from_file(icon_file)
            except Exception:
                pass
        self.win.connect("delete-event", self._on_win_delete)

        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_border_width(14)
        self.win.add(root)

        # 0. Escalating Update Banner (hidden until an update is available)
        self.update_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.update_banner.get_style_context().add_class("update-card")
        self.update_banner.set_no_show_all(True)
        self.lbl_update = Gtk.Label(label="", xalign=0)
        self.lbl_update.get_style_context().add_class("section-lbl")
        self.lbl_update.set_ellipsize(3)
        self.btn_update_now = Gtk.Button(label="Update")
        self.btn_update_now.get_style_context().add_class("primary-btn")
        self.btn_update_now.connect("clicked", self._on_update_now_clicked)
        self.btn_update_later = Gtk.Button(label="Later (30m)")
        self.btn_update_later.get_style_context().add_class("subtle-btn")
        self.btn_update_later.connect("clicked", self._on_update_later_clicked)
        self.update_banner.pack_start(self.lbl_update, True, True, 0)
        self.update_banner.pack_end(self.btn_update_later, False, False, 0)
        self.update_banner.pack_end(self.btn_update_now, False, False, 0)
        root.pack_start(self.update_banner, False, False, 0)

        # 1. Status Card
        status_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        status_card.get_style_context().add_class("card")
        st_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.lbl_status = Gtk.Label(label="Hezarfen Cast Ready", xalign=0)
        self.lbl_status.get_style_context().add_class("title-lbl")
        self.lbl_status.set_ellipsize(3)
        self.lbl_encoder = Gtk.Label(label="WebRTC GPU H.264", xalign=0)
        self.lbl_encoder.get_style_context().add_class("sub-lbl")
        self.lbl_encoder.set_ellipsize(3)
        st_text.pack_start(self.lbl_status, False, False, 0)
        st_text.pack_start(self.lbl_encoder, False, False, 0)
        status_card.pack_start(st_text, True, True, 0)

        self.btn_scan = Gtk.Button(label="Scan")
        self.btn_scan.get_style_context().add_class("primary-btn")
        self.btn_scan.connect("clicked", lambda *_: self._trigger_scan())
        status_card.pack_end(self.btn_scan, False, False, 0)

        self.btn_stop = Gtk.Button(label="Stop")
        self.btn_stop.get_style_context().add_class("danger-btn")
        self.btn_stop.connect("clicked", lambda *_: self._stop_cast())
        self.btn_stop.set_no_show_all(True)
        self.btn_stop.hide()
        status_card.pack_end(self.btn_stop, False, False, 0)
        root.pack_start(status_card, False, False, 0)

        # 2. Display / Quality / Engine / Audio Config Card
        cfg_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        cfg_card.get_style_context().add_class("card")

        row_mode = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.btn_mode_mirror = Gtk.Button(label="Mirror Screen")
        self.btn_mode_mirror.get_style_context().add_class("mode-btn")
        self.btn_mode_mirror.get_style_context().add_class("mode-active")
        self.btn_mode_mirror.connect("clicked", lambda *_: self._set_display_mode(False))
        self.btn_mode_extend = Gtk.Button(label="2nd Screen (Extend)")
        self.btn_mode_extend.get_style_context().add_class("mode-btn")
        self.btn_mode_extend.connect("clicked", lambda *_: self._set_display_mode(True))
        row_mode.pack_start(self.btn_mode_mirror, True, True, 0)
        row_mode.pack_start(self.btn_mode_extend, True, True, 0)
        cfg_card.pack_start(row_mode, False, False, 0)

        row_mon = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.lbl_mon = Gtk.Label(label="Display:", xalign=0)
        self.lbl_mon.set_size_request(58, -1)
        self.cmb_monitor = Gtk.ComboBoxText()
        self.cmb_monitor.connect("changed", self._on_config_changed)
        row_mon.pack_start(self.lbl_mon, False, False, 0)
        row_mon.pack_start(self.cmb_monitor, True, True, 0)
        cfg_card.pack_start(row_mon, False, False, 0)

        row_qe = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cmb_quality = Gtk.ComboBoxText()
        for qid, qlbl in QUALITIES:
            self.cmb_quality.append(qid, qlbl)
        self.cmb_quality.set_active_id("1080p60")
        self.cmb_quality.connect("changed", self._on_config_changed)

        self.cmb_engine = Gtk.ComboBoxText()
        for eid, elbl in ENGINES:
            self.cmb_engine.append(eid, elbl)
        self.cmb_engine.set_active_id("auto")
        self.cmb_engine.connect("changed", self._on_engine_changed)

        row_qe.pack_start(self.cmb_quality, True, True, 0)
        row_qe.pack_start(self.cmb_engine, True, True, 0)
        cfg_card.pack_start(row_qe, False, False, 0)

        self.chk_audio = Gtk.CheckButton(label="Stream System Audio to TV")
        self.chk_audio.set_active(True)
        self.chk_audio.connect("toggled", self._on_config_changed)
        cfg_card.pack_start(self.chk_audio, False, False, 0)

        row_icon = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        lbl_ic = Gtk.Label(label="Tray Icon:", xalign=0)
        lbl_ic.set_size_request(58, -1)
        self.img_icon_preview = Gtk.Image()
        self.cmb_icon = Gtk.ComboBoxText()
        for sid, slbl in ICON_STYLES:
            self.cmb_icon.append(sid, slbl)
        self.cmb_icon.set_active_id(self.icon_style)
        self.cmb_icon.connect("changed", self._on_icon_combo_changed)
        row_icon.pack_start(lbl_ic, False, False, 0)
        row_icon.pack_start(self.img_icon_preview, False, False, 0)
        row_icon.pack_start(self.cmb_icon, True, True, 0)
        cfg_card.pack_start(row_icon, False, False, 0)
        self._update_icon_preview()

        root.pack_start(cfg_card, False, False, 0)

        # 3. Devices List
        self.lbl_devices_hdr = Gtk.Label(label="TVs & Receivers • Click to Connect", xalign=0)
        self.lbl_devices_hdr.get_style_context().add_class("section-lbl")
        root.pack_start(self.lbl_devices_hdr, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_min_content_height(210)
        self.dev_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        scroll.add(self.dev_box)
        root.pack_start(scroll, True, True, 0)

        # 4. Collapsible Advanced Card (Manual IP + Web Receiver URL)
        exp = Gtk.Expander(label="Advanced Options (Manual IP & Web Receiver)")
        adv_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        adv_card.get_style_context().add_class("card")

        ip_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.ent_ip = Gtk.Entry()
        self.ent_ip.set_placeholder_text("TV IP (e.g. 192.168.1.50)")
        btn_add = Gtk.Button(label="Connect")
        btn_add.get_style_context().add_class("primary-btn")
        btn_add.connect("clicked", self._on_add_manual)
        ip_row.pack_start(self.ent_ip, True, True, 0)
        ip_row.pack_end(btn_add, False, False, 0)
        adv_card.pack_start(ip_row, False, False, 0)

        url_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.lbl_url = Gtk.Label(label="http://127.0.0.1:8989", xalign=0)
        self.lbl_url.get_style_context().add_class("sub-lbl")
        self.lbl_url.set_ellipsize(3)
        btn_copy = Gtk.Button(label="Copy")
        btn_copy.get_style_context().add_class("subtle-btn")
        btn_copy.connect("clicked", self._on_copy_url)
        btn_open = Gtk.Button(label="Open")
        btn_open.get_style_context().add_class("subtle-btn")
        btn_open.connect("clicked", lambda *_: webbrowser.open(self.stream_url))
        url_row.pack_start(self.lbl_url, True, True, 0)
        url_row.pack_end(btn_open, False, False, 0)
        url_row.pack_end(btn_copy, False, False, 0)
        adv_card.pack_start(url_row, False, False, 0)

        exp.add(adv_card)
        root.pack_end(exp, False, False, 0)

    def _on_win_delete(self, _win, _evt):
        if self.indicator is not None or self.status_icon is not None:
            self.win.hide()
            return True
        Gtk.main_quit()
        return False

    def show_control_window(self):
        self.refresh_all()
        self.win.show_all()
        self.win.present()

    def toggle_control_window(self):
        if self.win.is_visible():
            self.win.hide()
        else:
            self.show_control_window()

    def refresh_all(self):
        if not self.iface:
            self._connect_dbus()
        if not self.iface:
            return
        try:
            self._apply_state(dict(self.iface.GetState()))
            self._apply_monitors([dict(m) for m in self.iface.GetMonitors()])
            self._apply_devices([dict(d) for d in self.iface.GetDevices()])
        except dbus.DBusException:
            self.iface = None
        except Exception:
            pass

    def _poll_state(self):
        if not self.iface:
            self._connect_dbus()
            if self.iface:
                self.refresh_all()
            return True
        try:
            self._apply_state(dict(self.iface.GetState()))
        except dbus.DBusException:
            self.iface = None
        except Exception:
            pass
        return True

    def _on_state_changed(self, state):
        GLib.idle_add(self._apply_state, dict(state))

    def _on_devices_changed(self):
        if self.iface:
            try:
                devs = [dict(d) for d in self.iface.GetDevices()]
                GLib.idle_add(self._apply_devices, devs)
            except Exception:
                pass

    def _apply_state(self, st):
        self.state = st
        status = str(st.get("status", "idle"))
        active_name = str(st.get("active_device_name", ""))
        encoder = str(st.get("encoder", "WebRTC GPU H.264"))
        err = str(st.get("error", ""))
        self.stream_url = str(st.get("stream_url", "http://127.0.0.1:8989"))
        self.lbl_url.set_text(self.stream_url)

        is_active = status in ("casting", "connecting")
        vinfo = str(st.get("virtual_display_info", "") or "")
        if status == "casting":
            self.lbl_status.set_text(f"Casting: {active_name or 'Smart TV'}")
            sub_txt = f"{vinfo} • {self.stream_url}" if vinfo else f"Connected • {self.stream_url}"
            self.lbl_encoder.set_text(sub_txt)
            self.btn_stop.set_label("Stop")
            self.btn_stop.show()
            self.mi_stop.show()
        elif status == "connecting":
            self.lbl_status.set_text(f"Connecting: {active_name or 'Smart TV'}")
            self.lbl_encoder.set_text(err or vinfo or "Waiting for TV approval...")
            self.btn_stop.set_label("Cancel")
            self.btn_stop.show()
            self.mi_stop.show()
        elif bool(st.get("scanning", False)):
            self.lbl_status.set_text("Scanning Devices...")
            self.lbl_encoder.set_text("Searching LG, Android TV, Samsung, DLNA, Miracast...")
            self.btn_stop.hide()
            self.mi_stop.hide()
        else:
            self.lbl_status.set_text("Hezarfen Cast Ready")
            self.lbl_encoder.set_text(err if err else f"{encoder} • v{APP_VERSION}")
            self.btn_stop.hide()
            self.mi_stop.hide()

        upd_avail = bool(st.get("update_available", False))
        upd_ver = str(st.get("update_version", "") or "")
        upd_status = str(st.get("update_status", "") or "")
        upd_err = str(st.get("update_error", "") or "")
        self._update_url = str(st.get("update_url", "") or RELEASES_URL)
        snooze_min = int(st.get("update_next_snooze_min", 30) or 30)
        if upd_status in ("checking", "downloading", "verifying", "installing", "restarting"):
            status_labels = {
                "checking": "Checking for update...",
                "downloading": f"Downloading v{upd_ver}...",
                "verifying": "Verifying SHA-256...",
                "installing": "Installing update...",
                "restarting": "Restarting services...",
            }
            self.lbl_update.set_text(status_labels.get(upd_status, "Updating..."))
            self.btn_update_now.set_sensitive(False)
            self.btn_update_later.hide()
            self.update_banner.show_all()
            self.btn_update_later.hide()
        elif upd_status == "error" and upd_err:
            self.lbl_update.set_text(f"Update error: {upd_err[:42]}")
            self.btn_update_now.set_label("Open Release")
            self.btn_update_now.set_sensitive(True)
            self.btn_update_later.set_label("Later (1h)" if snooze_min >= 60 else "Later (30m)")
            self.update_banner.show_all()
        elif upd_avail and upd_ver:
            self.lbl_update.set_text(f"New update: v{upd_ver}")
            self.btn_update_now.set_label("Update")
            self.btn_update_now.set_sensitive(True)
            self.btn_update_later.set_label("Later (1h)" if snooze_min >= 60 else "Later (30m)")
            self.update_banner.show_all()
        else:
            self.update_banner.hide()

        icon_path = _resolve_tray_icon(self.icon_style, active=is_active)
        if self.indicator is not None:
            self.indicator.set_icon_full(icon_path, "Hezarfen Cast")
        elif self.status_icon is not None and os.path.exists(icon_path):
            self.status_icon.set_from_file(icon_path)
        self._update_icon_preview(is_active)

        self._updating_ui = True
        try:
            self.mi_upd_rem.set_active(bool(st.get("update_reminders_enabled", True)))
            self.mi_auto_upd.set_active(bool(st.get("auto_update_enabled", True)))
            q = str(st.get("quality", "1080p60"))
            self.cmb_quality.set_active_id(q)
            eng = str(st.get("preferred_engine", "auto"))
            self.cmb_engine.set_active_id(eng)
            self.chk_audio.set_active(bool(st.get("audio_enabled", True)))
            sel_mon = str(st.get("selected_monitor", ""))
            if sel_mon:
                want_ext = sel_mon.startswith("extend") or sel_mon.startswith("win-")
                if want_ext != self._extend_mode:
                    self._extend_mode = want_ext
                    self._refresh_mode_buttons()
                    self._populate_monitors_combo(sel_mon)
                self.cmb_monitor.set_active_id(sel_mon)
        finally:
            self._updating_ui = False
        return False

    def _refresh_mode_buttons(self):
        sc_m = self.btn_mode_mirror.get_style_context()
        sc_e = self.btn_mode_extend.get_style_context()
        if self._extend_mode:
            sc_m.remove_class("mode-active")
            sc_e.add_class("mode-active")
            self.lbl_mon.set_text("2nd Scrn:")
        else:
            sc_e.remove_class("mode-active")
            sc_m.add_class("mode-active")
            self.lbl_mon.set_text("Display:")

    def _set_display_mode(self, extend_mode):
        self._extend_mode = bool(extend_mode)
        self._refresh_mode_buttons()
        self._updating_ui = True
        try:
            self._populate_monitors_combo("")
        finally:
            self._updating_ui = False
        self._on_config_changed()

    def _populate_monitors_combo(self, preferred_id=""):
        sel_id = preferred_id or str(self.state.get("selected_monitor", "")) or self.cmb_monitor.get_active_id() or ""
        self.cmb_monitor.remove_all()
        for m in self.monitors:
            mid = str(m.get("id", ""))
            lbl = str(m.get("label", mid))
            is_ext = mid.startswith("extend") or mid.startswith("win-")
            if mid and (is_ext == self._extend_mode):
                self.cmb_monitor.append(mid, lbl)
        if sel_id:
            self.cmb_monitor.set_active_id(sel_id)
        if self.cmb_monitor.get_active() < 0:
            self.cmb_monitor.set_active(0)

    def _apply_monitors(self, mons):
        self.monitors = mons
        self._updating_ui = True
        try:
            sel_id = str(self.state.get("selected_monitor", "")) or self.cmb_monitor.get_active_id() or ""
            if sel_id:
                self._extend_mode = sel_id.startswith("extend") or sel_id.startswith("win-")
            self._refresh_mode_buttons()
            self._populate_monitors_combo(sel_id)
        finally:
            self._updating_ui = False
        return False

    def _apply_devices(self, devs):
        self.devices = devs
        for child in list(self.dev_box.get_children()):
            self.dev_box.remove(child)

        self.lbl_devices_hdr.set_text(f"TVs & Receivers ({len(devs)}) • Click to Connect")
        for d in devs:
            did = str(d.get("id", ""))
            name = str(d.get("name", did))
            details = str(d.get("details", ""))
            st = str(d.get("state", "available"))

            btn = Gtk.Button()
            sc = btn.get_style_context()
            sc.add_class("device-btn")
            if st == "casting":
                sc.add_class("device-casting")
            elif st == "connecting":
                sc.add_class("device-connecting")

            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            txt = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            l1 = Gtk.Label(label=name, xalign=0)
            l1.get_style_context().add_class("title-lbl")
            l1.set_ellipsize(3)
            l2 = Gtk.Label(label=details, xalign=0)
            l2.get_style_context().add_class("sub-lbl")
            l2.set_ellipsize(3)
            txt.pack_start(l1, False, False, 0)
            txt.pack_start(l2, False, False, 0)
            row.pack_start(txt, True, True, 0)

            badge = "LIVE" if st == "casting" else ("..." if st == "connecting" else "Cast")
            lb = Gtk.Label(label=badge)
            lb.get_style_context().add_class("section-lbl")
            row.pack_end(lb, False, False, 0)

            btn.add(row)
            btn.connect("clicked", self._on_device_clicked, did, st)
            self.dev_box.pack_start(btn, False, False, 0)

        self.dev_box.show_all()
        return False

    def _on_device_clicked(self, _btn, dev_id, st):
        if not self.iface:
            return
        try:
            if st in ("casting", "connecting"):
                self.iface.StopCast()
            else:
                self.iface.StartCast(dev_id)
        except Exception:
            pass

    def _on_config_changed(self, *_args):
        if self._updating_ui or not self.iface:
            return
        mon = self.cmb_monitor.get_active_id() or ""
        qual = self.cmb_quality.get_active_id() or "1080p60"
        audio = bool(self.chk_audio.get_active())
        try:
            self.iface.SetConfig(mon, audio, qual)
        except Exception:
            pass

    def _on_engine_changed(self, *_args):
        if self._updating_ui or not self.iface:
            return
        eng = self.cmb_engine.get_active_id() or "auto"
        try:
            self.iface.SetPreferredEngine(eng)
        except Exception:
            pass

    def _trigger_scan(self):
        if self.iface:
            try:
                self.iface.ScanDevices()
            except Exception:
                pass

    def _stop_cast(self):
        if self.iface:
            try:
                self.iface.StopCast()
            except Exception:
                pass

    def _on_add_manual(self, *_args):
        ip = self.ent_ip.get_text().strip()
        if not ip or not self.iface:
            return
        self.ent_ip.set_text("")
        try:
            dev_id = str(self.iface.AddManualDevice(ip, "", "auto"))
            if dev_id:
                self.iface.StartCast(dev_id)
        except Exception:
            pass

    def _update_icon_preview(self, is_active=False):
        path = _resolve_tray_icon(self.icon_style, active=is_active)
        if os.path.exists(path):
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 20, 20, True)
                self.img_icon_preview.set_from_pixbuf(pb)
                return
            except Exception:
                pass
        self.img_icon_preview.set_from_icon_name(path, Gtk.IconSize.MENU)

    def _set_icon_style(self, style_id):
        if style_id not in {k for k, _ in ICON_STYLES}:
            return
        self.icon_style = style_id
        self.settings["tray_icon"] = style_id
        _save_settings(self.settings)
        self._updating_ui = True
        try:
            self.cmb_icon.set_active_id(style_id)
        finally:
            self._updating_ui = False
        is_active = str(self.state.get("status", "idle")) in ("casting", "connecting")
        icon_path = _resolve_tray_icon(self.icon_style, active=is_active)
        if self.indicator is not None:
            self.indicator.set_icon_full(icon_path, "Hezarfen Cast")
        elif self.status_icon is not None and os.path.exists(icon_path):
            self.status_icon.set_from_file(icon_path)
        self._update_icon_preview(is_active)

    def _on_icon_combo_changed(self, combo):
        if self._updating_ui:
            return
        sid = combo.get_active_id()
        if sid:
            self._set_icon_style(sid)

    def _on_update_now_clicked(self, *_args):
        if self.btn_update_now.get_label() == "Open Release":
            url = self._update_url or RELEASES_URL
            if url.startswith("https://github.com/yemredev/hezarfen-cast/releases/") or url.startswith("https://github.com/jigerdev/hezarfen-cast/releases/"):
                webbrowser.open(url)
            self.update_banner.hide()
            return
        if self.iface:
            try:
                ok, msg = self.iface.InstallUpdate()
                if not ok:
                    self.lbl_update.set_text(str(msg)[:48])
                    self.btn_update_now.set_label("Open Release")
                else:
                    self.lbl_update.set_text("Downloading update...")
                    self.btn_update_now.set_sensitive(False)
                return
            except Exception:
                pass
        url = self._update_url or RELEASES_URL
        if url.startswith("https://github.com/yemredev/hezarfen-cast/releases/") or url.startswith("https://github.com/jigerdev/hezarfen-cast/releases/"):
            webbrowser.open(url)
        self.update_banner.hide()

    def _on_toggle_auto_update(self, item):
        if self._updating_ui or not self.iface:
            return
        try:
            self.iface.SetAutoUpdateEnabled(bool(item.get_active()))
        except Exception:
            pass

    def _on_update_later_clicked(self, *_args):
        self.update_banner.hide()
        if self.iface:
            try:
                self.iface.DismissUpdateReminder()
            except Exception:
                pass

    def _check_updates_manual(self):
        if not self.iface:
            return
        try:
            has_upd, ver, url = self.iface.CheckForUpdates()
            if has_upd and ver:
                self._update_url = str(url) or RELEASES_URL
                self.lbl_update.set_text(f"New update: v{ver}")
                self.update_banner.show_all()
                self.show_control_window()
        except Exception:
            pass

    def _on_toggle_update_reminders(self, item):
        if self._updating_ui or not self.iface:
            return
        try:
            self.iface.SetUpdateRemindersEnabled(bool(item.get_active()))
        except Exception:
            pass

    def _on_copy_url(self, btn):
        cb = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        cb.set_text(self.stream_url, -1)
        btn.set_label("Copied")
        GLib.timeout_add(1400, lambda: (btn.set_label("Copy"), False)[-1])


class _TraySingleInstance(dbus.service.Object):
    def __init__(self, bus_name, app):
        super().__init__(bus_name, TRAY_DBUS_PATH)
        self._app = app

    @dbus.service.method(TRAY_DBUS_IFACE, in_signature="", out_signature="b")
    def ShowWindow(self):
        GLib.idle_add(self._app.show_control_window)
        return dbus.Boolean(True)


def _run_cli_update():
    daemon_dir = os.path.join(ROOT_DIR, "daemon")
    if daemon_dir not in sys.path:
        sys.path.insert(0, daemon_dir)
    from hezarfen_updater import UpdateReminderManager
    mgr = UpdateReminderManager(APP_VERSION)
    ok, msg = mgr.install_update(
        on_status=lambda st, err: print(f"[hezarfen-cast] {st}" + (f": {err}" if err else ""), flush=True),
    )
    print(f"[hezarfen-cast] {msg}")
    return 0 if ok or "Already up to date" in msg else 1


def main():
    parser = argparse.ArgumentParser(description="Hezarfen Cast - Universal Linux Screen Mirroring")
    parser.add_argument("--version", action="version", version=f"Hezarfen Cast {APP_VERSION}")
    parser.add_argument("--update", action="store_true", help="Download, SHA-256 verify, and install the latest release")
    parser.add_argument("--window", action="store_true", help="Open the control window immediately")
    parser.add_argument(
        "--icon-style",
        choices=[k for k, _ in ICON_STYLES],
        default=None,
        help="Set system tray icon style (hezarfen, minimal, wing, classic)",
    )
    args = parser.parse_args()
    if args.update:
        sys.exit(_run_cli_update())

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SessionBus()
    tray_bus_name = None
    try:
        tray_bus_name = dbus.service.BusName(
            TRAY_DBUS_SERVICE,
            bus,
            allow_replacement=False,
            replace_existing=False,
            do_not_queue=True,
        )
    except dbus.exceptions.NameExistsException:
        try:
            obj = bus.get_object(TRAY_DBUS_SERVICE, TRAY_DBUS_PATH)
            dbus.Interface(obj, TRAY_DBUS_IFACE).ShowWindow()
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGINT, signal.SIG_DFL)
    app = HezarfenTrayApp(show_window=args.window, icon_style_override=args.icon_style)
    _single_instance_obj = _TraySingleInstance(tray_bus_name, app)
    Gtk.main()


if __name__ == "__main__":
    main()
