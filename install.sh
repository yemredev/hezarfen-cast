#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Hezarfen Cast - Universal Linux Installer
# Supports Debian, Ubuntu, Linux Mint, Pop!_OS, Deepin, Fedora, Arch, Manjaro, openSUSE.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALL_DIR="${HOME}/.local/share/hezarfen-cast"
BIN_DIR="${HOME}/.local/bin"
ICON_DIR="${HOME}/.local/share/icons/hicolor/scalable/apps"
APP_DIR="${HOME}/.local/share/applications"
SYSTEMD_DIR="${HOME}/.config/systemd/user"
DBUS_DIR="${HOME}/.local/share/dbus-1/services"

SKIP_DEPS=0
WANT_DEEPIN_DOCK=0
NO_START=0

for arg in "$@"; do
  case "$arg" in
    --skip-deps) SKIP_DEPS=1 ;;
    --deepin-dock) WANT_DEEPIN_DOCK=1 ;;
    --no-start) NO_START=1 ;;
    -h|--help)
      cat <<'EOF'
Usage: ./install.sh [OPTIONS]

Options:
  --skip-deps     Skip installing system packages via apt/dnf/pacman/zypper
  --deepin-dock   Also build and enable the native Deepin 25 Dock C++ plugin
  --no-start      Install files without starting systemd user services
  -h, --help      Show this help message
EOF
      exit 0
      ;;
  esac
done

log() { printf '\033[1;34m[hezarfen-cast]\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m[hezarfen-cast]\033[0m %s\n' "$*"; }

install_deps() {
  if [[ "$SKIP_DEPS" -eq 1 ]]; then
    log "Skipping system dependency installation (--skip-deps)."
    return
  fi

  local sudo_cmd=""
  if [[ "$EUID" -ne 0 ]]; then
    if command -v sudo >/dev/null 2>&1; then
      sudo_cmd="sudo"
    elif command -v pkexec >/dev/null 2>&1; then
      sudo_cmd="pkexec"
    else
      warn "Neither sudo nor pkexec found; install dependencies manually and re-run with --skip-deps."
      return
    fi
  fi

  if command -v apt-get >/dev/null 2>&1; then
    log "Detected Debian / Ubuntu / Mint / Deepin (apt). Installing runtime dependencies..."
    $sudo_cmd apt-get update -qq
    $sudo_cmd apt-get install -y \
      python3 python3-dbus python3-gi python3-pychromecast python3-xlib python3-pil \
      gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0 \
      gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
      gstreamer1.0-plugins-ugly gstreamer1.0-nice gstreamer1.0-x \
      ffmpeg avahi-utils wmctrl xdotool x11-utils x11-xserver-utils pulseaudio-utils
    # Optional system tray indicator (best-effort; Gtk.StatusIcon fallback works if unavailable)
    $sudo_cmd apt-get install -y gir1.2-ayatanaappindicator3-0.1 2>/dev/null || \
      $sudo_cmd apt-get install -y gir1.2-appindicator3-0.1 2>/dev/null || true
  elif command -v dnf >/dev/null 2>&1; then
    log "Detected Fedora / RHEL (dnf). Installing runtime dependencies..."
    $sudo_cmd dnf install -y \
      python3 python3-dbus python3-gobject python3-pychromecast python3-xlib python3-pillow \
      gtk3 libayatana-appindicator-gtk3 \
      gstreamer1 gstreamer1-plugins-base gstreamer1-plugins-good \
      gstreamer1-plugins-bad-free gstreamer1-plugins-ugly-free gstreamer1-plugin-nice \
      ffmpeg-free avahi-tools wmctrl xdotool xorg-x11-utils pulseaudio-utils || true
  elif command -v pacman >/dev/null 2>&1; then
    log "Detected Arch / Manjaro (pacman). Installing runtime dependencies..."
    $sudo_cmd pacman -S --needed --noconfirm \
      python python-dbus python-gobject gtk3 libayatana-appindicator python-xlib python-pillow \
      gstreamer gst-plugins-base gst-plugins-good gst-plugins-bad gst-plugins-ugly libnice \
      ffmpeg avahi wmctrl xdotool xorg-xwininfo xorg-xrandr libpulse
    python3 -m pip install --user --break-system-packages pychromecast 2>/dev/null || true
  elif command -v zypper >/dev/null 2>&1; then
    log "Detected openSUSE (zypper). Installing runtime dependencies..."
    $sudo_cmd zypper install -y \
      python3 python3-dbus-python python3-gobject gtk3 typelib-1_0-AyatanaAppIndicator3-0_1 python3-xlib python3-Pillow \
      gstreamer gstreamer-plugins-base gstreamer-plugins-good gstreamer-plugins-bad \
      gstreamer-plugins-ugly gstreamer-plugin-nice ffmpeg avahi-utils wmctrl xdotool xwininfo pulseaudio-utils || true
    python3 -m pip install --user --break-system-packages pychromecast 2>/dev/null || true
  else
    warn "Unsupported package manager. See README.md for manual dependency list."
  fi
}

install_files() {
  log "Installing Hezarfen Cast into ${INSTALL_DIR}..."
  mkdir -p "${INSTALL_DIR}"/{daemon,ui,assets/icons,plugins} "${BIN_DIR}" "${ICON_DIR}" "${APP_DIR}" "${SYSTEMD_DIR}" "${DBUS_DIR}"

  cp -a "${REPO_DIR}/daemon/"*.py "${REPO_DIR}/daemon/web_receiver.html" "${INSTALL_DIR}/daemon/"
  cp -a "${REPO_DIR}/ui/"*.py "${INSTALL_DIR}/ui/"
  if [[ -f "${REPO_DIR}/VERSION" ]]; then
    cp -a "${REPO_DIR}/VERSION" "${INSTALL_DIR}/VERSION"
  fi
  cp -a "${REPO_DIR}/assets/"*.svg "${INSTALL_DIR}/assets/"
  cp -a "${REPO_DIR}/assets/icons/"*.svg "${INSTALL_DIR}/assets/icons/"
  chmod +x "${INSTALL_DIR}/daemon/hezarfen_daemon.py" "${INSTALL_DIR}/ui/hezarfen_tray.py"

  # CLI & Desktop launcher wrapper (works from terminal, dock, panel, or app menu)
  cat > "${BIN_DIR}/hezarfen-cast" <<EOF
#!/usr/bin/env bash
exec /usr/bin/python3 "${INSTALL_DIR}/ui/hezarfen_tray.py" "\$@"
EOF
  chmod +x "${BIN_DIR}/hezarfen-cast"

  # Scalable freedesktop icons (default badge + all 4 selectable tray icon styles)
  cp -a "${REPO_DIR}/assets/hezarfen-cast.svg" "${ICON_DIR}/hezarfen-cast.svg"
  cp -a "${REPO_DIR}/assets/hezarfen-cast-tray.svg" "${ICON_DIR}/hezarfen-cast-tray.svg"
  cp -a "${REPO_DIR}/assets/hezarfen-cast-tray-active.svg" "${ICON_DIR}/hezarfen-cast-tray-active.svg"
  for ic in "${REPO_DIR}/assets/icons/"tray-*.svg; do
    cp -a "$ic" "${ICON_DIR}/hezarfen-cast-$(basename "$ic")"
  done
  gtk-update-icon-cache -f -t "${HOME}/.local/share/icons/hicolor" 2>/dev/null || true

  # .desktop application entry (pinnable to GNOME Dash, KDE Panel, Plank, XFCE, Deepin, etc.)
  sed "s|^Exec=.*|Exec=${BIN_DIR}/hezarfen-cast --window|" \
    "${REPO_DIR}/assets/hezarfen-cast.desktop" > "${APP_DIR}/hezarfen-cast.desktop"
  update-desktop-database "${APP_DIR}" 2>/dev/null || true

  # D-Bus activation file
  cat > "${DBUS_DIR}/org.hezarfen.Cast1.service" <<EOF
[D-BUS Service]
Name=org.hezarfen.Cast1
Exec=/usr/bin/python3 ${INSTALL_DIR}/daemon/hezarfen_daemon.py
SystemdService=hezarfen-daemon.service
EOF

  # Systemd user services
  local uid_num
  uid_num="$(id -u)"
  sed "s|@INSTALL_DIR@|${INSTALL_DIR}|g; s|@UID@|${uid_num}|g" \
    "${REPO_DIR}/systemd/hezarfen-daemon.service.in" > "${SYSTEMD_DIR}/hezarfen-daemon.service"
  sed "s|@INSTALL_DIR@|${INSTALL_DIR}|g; s|@UID@|${uid_num}|g" \
    "${REPO_DIR}/systemd/hezarfen-tray.service.in" > "${SYSTEMD_DIR}/hezarfen-tray.service"

  # Optional Deepin 25 native Dock plugin
  if [[ "$WANT_DEEPIN_DOCK" -eq 1 ]] && [[ -x /usr/libexec/trayplugin-loader ]]; then
    log "Building optional Deepin 25 native Dock plugin..."
    local bdir
    bdir="$(mktemp -d)"
    trap 'rm -rf "$bdir"' RETURN
    cmake -S "${REPO_DIR}/plugins/deepin-dock" -B "$bdir" -DCMAKE_BUILD_TYPE=Release
    cmake --build "$bdir" -j"$(nproc)"
    # The running Dock has this file mapped; overwriting it in place crashes the plugin.
    cp -a --remove-destination "${bdir}/libhezarfen-dock-plugin.so" "${INSTALL_DIR}/plugins/"
    sed "s|@INSTALL_DIR@|${INSTALL_DIR}|g; s|@UID@|${uid_num}|g" \
      "${REPO_DIR}/systemd/hezarfen-deepin-dock.service.in" > "${SYSTEMD_DIR}/hezarfen-deepin-dock.service"
  fi
}

enable_services() {
  if [[ "$NO_START" -eq 1 ]]; then
    log "Installed files without starting services (--no-start)."
    return
  fi

  systemctl --user daemon-reload
  systemctl --user enable --now hezarfen-daemon.service
  systemctl --user try-restart hezarfen-daemon.service

  if [[ "$WANT_DEEPIN_DOCK" -eq 1 ]] && [[ -f "${SYSTEMD_DIR}/hezarfen-deepin-dock.service" ]]; then
    systemctl --user disable --now hezarfen-tray.service 2>/dev/null || true
    systemctl --user enable --now hezarfen-deepin-dock.service
    systemctl --user try-restart hezarfen-deepin-dock.service
    log "Deepin 25 Dock plugin + daemon enabled and running!"
  else
    systemctl --user enable --now hezarfen-tray.service
    systemctl --user try-restart hezarfen-tray.service
    log "Universal Linux Tray + daemon enabled and running!"
  fi
}

install_deps
install_files
enable_services

log "Done! Launch anytime from your app menu ('Hezarfen Cast'), system tray, or run: hezarfen-cast --window"
