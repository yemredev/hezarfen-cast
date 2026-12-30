#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build Linux release packages (.tar.gz and .deb) into ./dist/
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_VERSION="1.1.0"
if [[ -f "${ROOT_DIR}/VERSION" ]]; then
  DEFAULT_VERSION="$(tr -d '[:space:]' < "${ROOT_DIR}/VERSION")"
fi
RAW_VERSION="${1:-${DEFAULT_VERSION}}"
VERSION="${RAW_VERSION#v}"
DIST_DIR="${ROOT_DIR}/dist"

rm -rf "${DIST_DIR}"
mkdir -p "${DIST_DIR}"

# 1. Portable Linux tarball (.tar.gz)
STAGE_TAR="$(mktemp -d)"
trap 'rm -rf "$STAGE_TAR"' EXIT
TAR_NAME="hezarfen-cast-${VERSION}"
mkdir -p "${STAGE_TAR}/${TAR_NAME}"
cp -a \
  "${ROOT_DIR}/README.md" \
  "${ROOT_DIR}/LICENSE" \
  "${ROOT_DIR}/VERSION" \
  "${ROOT_DIR}/CHANGELOG.md" \
  "${ROOT_DIR}/ROADMAP.md" \
  "${ROOT_DIR}/SECURITY.md" \
  "${ROOT_DIR}/install.sh" \
  "${ROOT_DIR}/uninstall.sh" \
  "${ROOT_DIR}/assets" \
  "${ROOT_DIR}/daemon" \
  "${ROOT_DIR}/ui" \
  "${ROOT_DIR}/systemd" \
  "${ROOT_DIR}/plugins" \
  "${STAGE_TAR}/${TAR_NAME}/"
tar -C "${STAGE_TAR}" -czf "${DIST_DIR}/hezarfen-cast-${VERSION}-linux.tar.gz" "${TAR_NAME}"

# 2. Debian / Ubuntu / Deepin package (.deb)
if command -v dpkg-deb >/dev/null 2>&1; then
  DEB_ROOT="$(mktemp -d)"
  chmod 0755 "${DEB_ROOT}"
  trap 'rm -rf "$STAGE_TAR" "$DEB_ROOT"' EXIT

  APP_DIR="${DEB_ROOT}/usr/lib/hezarfen-cast"
  mkdir -p \
    "${DEB_ROOT}/DEBIAN" \
    "${APP_DIR}/daemon" \
    "${APP_DIR}/ui" \
    "${APP_DIR}/assets/icons" \
    "${DEB_ROOT}/usr/bin" \
    "${DEB_ROOT}/usr/share/applications" \
    "${DEB_ROOT}/usr/share/icons/hicolor/scalable/apps" \
    "${DEB_ROOT}/usr/share/dbus-1/services" \
    "${DEB_ROOT}/usr/lib/systemd/user" \
    "${DEB_ROOT}/usr/share/doc/hezarfen-cast"

  cp -a "${ROOT_DIR}/daemon/"*.py "${ROOT_DIR}/daemon/web_receiver.html" "${APP_DIR}/daemon/"
  cp -a "${ROOT_DIR}/ui/"*.py "${APP_DIR}/ui/"
  cp -a "${ROOT_DIR}/VERSION" "${APP_DIR}/VERSION"
  cp -a "${ROOT_DIR}/assets/"*.svg "${APP_DIR}/assets/"
  cp -a "${ROOT_DIR}/assets/icons/"*.svg "${APP_DIR}/assets/icons/"
  chmod 0755 "${APP_DIR}/daemon/hezarfen_daemon.py" "${APP_DIR}/ui/hezarfen_tray.py"

  cat > "${DEB_ROOT}/usr/bin/hezarfen-cast" <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/lib/hezarfen-cast/ui/hezarfen_tray.py "$@"
EOF
  chmod 0755 "${DEB_ROOT}/usr/bin/hezarfen-cast"

  sed "s|^Exec=.*|Exec=/usr/bin/hezarfen-cast --window|" \
    "${ROOT_DIR}/assets/hezarfen-cast.desktop" > "${DEB_ROOT}/usr/share/applications/hezarfen-cast.desktop"

  cp -a "${ROOT_DIR}/assets/hezarfen-cast.svg" "${DEB_ROOT}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast.svg"
  cp -a "${ROOT_DIR}/assets/hezarfen-cast-tray.svg" "${DEB_ROOT}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-tray.svg"
  cp -a "${ROOT_DIR}/assets/hezarfen-cast-tray-active.svg" "${DEB_ROOT}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-tray-active.svg"
  for ic in "${ROOT_DIR}/assets/icons/"tray-*.svg; do
    cp -a "$ic" "${DEB_ROOT}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-$(basename "$ic")"
  done

  cat > "${DEB_ROOT}/usr/share/dbus-1/services/org.hezarfen.Cast1.service" <<'EOF'
[D-BUS Service]
Name=org.hezarfen.Cast1
Exec=/usr/bin/python3 /usr/lib/hezarfen-cast/daemon/hezarfen_daemon.py
SystemdService=hezarfen-daemon.service
EOF

  sed "s|@INSTALL_DIR@|/usr/lib/hezarfen-cast|g; s|@UID@|%U|g" \
    "${ROOT_DIR}/systemd/hezarfen-daemon.service.in" > "${DEB_ROOT}/usr/lib/systemd/user/hezarfen-daemon.service"
  sed "s|@INSTALL_DIR@|/usr/lib/hezarfen-cast|g; s|@UID@|%U|g" \
    "${ROOT_DIR}/systemd/hezarfen-tray.service.in" > "${DEB_ROOT}/usr/lib/systemd/user/hezarfen-tray.service"

  cp -a "${ROOT_DIR}/README.md" "${DEB_ROOT}/usr/share/doc/hezarfen-cast/README.md"
  cp -a "${ROOT_DIR}/CHANGELOG.md" "${DEB_ROOT}/usr/share/doc/hezarfen-cast/CHANGELOG.md"
  cp -a "${ROOT_DIR}/LICENSE" "${DEB_ROOT}/usr/share/doc/hezarfen-cast/copyright"

  cat > "${DEB_ROOT}/DEBIAN/control" <<EOF
Package: hezarfen-cast
Version: ${VERSION}
Section: video
Priority: optional
Architecture: all
Maintainer: jigerdev <261139265+jigerdev@users.noreply.github.com>
Homepage: https://github.com/yemredev/hezarfen-cast
Depends: python3, python3-dbus, python3-gi, python3-xlib, python3-pil, gir1.2-gtk-3.0, gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, gir1.2-gst-plugins-bad-1.0, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, gstreamer1.0-plugins-bad, gstreamer1.0-nice, gstreamer1.0-x, ffmpeg, x11-utils, x11-xserver-utils, pulseaudio-utils
Recommends: python3-pychromecast, gir1.2-ayatanaappindicator3-0.1, avahi-utils, wmctrl, xdotool
Description: Ultra-low-latency Linux screen mirroring via GPU WebRTC
 Hezarfen Cast mirrors your Linux desktop and system audio to Smart TVs
 (LG webOS, Android TV / Chromecast, Samsung Tizen, DLNA, AirPlay, Miracast)
 and web browsers using hardware-accelerated WebRTC H.264 + Opus audio.
EOF

  cat > "${DEB_ROOT}/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
update-desktop-database /usr/share/applications 2>/dev/null || true
EOF
  chmod 0755 "${DEB_ROOT}/DEBIAN/postinst"

  cat > "${DEB_ROOT}/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
gtk-update-icon-cache -f -t /usr/share/icons/hicolor 2>/dev/null || true
update-desktop-database /usr/share/applications 2>/dev/null || true
EOF
  chmod 0755 "${DEB_ROOT}/DEBIAN/postrm"

  dpkg-deb --root-owner-group --build "${DEB_ROOT}" "${DIST_DIR}/hezarfen-cast_${VERSION}_all.deb"
fi

ls -lh "${DIST_DIR}"
