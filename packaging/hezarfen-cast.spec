%{!?_version: %define _version 1.2.4}

Name:           hezarfen-cast
Version:        %{_version}
Release:        1%{?dist}
Summary:        Ultra-low-latency Linux screen mirroring via GPU WebRTC (H.264 + Opus)
License:        GPL-3.0-or-later
URL:            https://github.com/yemredev/hezarfen-cast
BuildArch:      noarch

Requires:       python3
Requires:       python3-dbus
Requires:       python3-gobject
Requires:       python3-xlib
Requires:       python3-pillow
Requires:       gtk3
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Requires:       gstreamer1-plugins-bad-free
Requires:       gstreamer1-plugin-nice
Requires:       pulseaudio-utils
Recommends:     xrandr
Recommends:     xwininfo
Recommends:     xdotool
Recommends:     wmctrl

%description
Hezarfen Cast mirrors your Linux desktop and system audio to Smart TVs
(LG webOS, Android TV / Chromecast, Samsung Tizen, DLNA, AirPlay, Miracast)
and web browsers using hardware-accelerated WebRTC H.264 + Opus audio.

%prep
# Built directly from local source tree via --define "_sourcedir ..."

%build

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}/usr/lib/hezarfen-cast/{daemon,ui,assets/icons}
mkdir -p %{buildroot}/usr/bin
mkdir -p %{buildroot}/usr/share/applications
mkdir -p %{buildroot}/usr/share/icons/hicolor/scalable/apps
mkdir -p %{buildroot}/usr/share/dbus-1/services
mkdir -p %{buildroot}%{_userunitdir}
mkdir -p %{buildroot}/usr/share/doc/hezarfen-cast

cp -a %{_sourcedir}/daemon/*.py %{_sourcedir}/daemon/web_receiver.html %{buildroot}/usr/lib/hezarfen-cast/daemon/
cp -a %{_sourcedir}/ui/*.py %{buildroot}/usr/lib/hezarfen-cast/ui/
cp -a %{_sourcedir}/VERSION %{buildroot}/usr/lib/hezarfen-cast/VERSION
cp -a %{_sourcedir}/assets/*.svg %{buildroot}/usr/lib/hezarfen-cast/assets/
cp -a %{_sourcedir}/assets/icons/*.svg %{buildroot}/usr/lib/hezarfen-cast/assets/icons/
chmod 0755 %{buildroot}/usr/lib/hezarfen-cast/daemon/hezarfen_daemon.py
chmod 0755 %{buildroot}/usr/lib/hezarfen-cast/ui/hezarfen_tray.py

cat > %{buildroot}/usr/bin/hezarfen-cast <<'EOF'
#!/usr/bin/env bash
exec /usr/bin/python3 /usr/lib/hezarfen-cast/ui/hezarfen_tray.py "$@"
EOF
chmod 0755 %{buildroot}/usr/bin/hezarfen-cast

sed "s|^Exec=.*|Exec=/usr/bin/hezarfen-cast --window|" \
  %{_sourcedir}/assets/hezarfen-cast.desktop > %{buildroot}/usr/share/applications/hezarfen-cast.desktop

cp -a %{_sourcedir}/assets/hezarfen-cast.svg %{buildroot}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast.svg
cp -a %{_sourcedir}/assets/hezarfen-cast-tray.svg %{buildroot}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-tray.svg
cp -a %{_sourcedir}/assets/hezarfen-cast-tray-active.svg %{buildroot}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-tray-active.svg
for ic in %{_sourcedir}/assets/icons/tray-*.svg; do
  cp -a "$ic" "%{buildroot}/usr/share/icons/hicolor/scalable/apps/hezarfen-cast-$(basename "$ic")"
done

cat > %{buildroot}/usr/share/dbus-1/services/org.hezarfen.Cast1.service <<'EOF'
[D-BUS Service]
Name=org.hezarfen.Cast1
Exec=/usr/bin/python3 /usr/lib/hezarfen-cast/daemon/hezarfen_daemon.py
SystemdService=hezarfen-daemon.service
EOF

sed "s|@INSTALL_DIR@|/usr/lib/hezarfen-cast|g; s|@UID@|%%U|g" \
  %{_sourcedir}/systemd/hezarfen-daemon.service.in > %{buildroot}%{_userunitdir}/hezarfen-daemon.service
sed "s|@INSTALL_DIR@|/usr/lib/hezarfen-cast|g; s|@UID@|%%U|g" \
  %{_sourcedir}/systemd/hezarfen-tray.service.in > %{buildroot}%{_userunitdir}/hezarfen-tray.service

cp -a %{_sourcedir}/README.md %{buildroot}/usr/share/doc/hezarfen-cast/README.md
cp -a %{_sourcedir}/CHANGELOG.md %{buildroot}/usr/share/doc/hezarfen-cast/CHANGELOG.md
cp -a %{_sourcedir}/LICENSE %{buildroot}/usr/share/doc/hezarfen-cast/LICENSE

%files
/usr/lib/hezarfen-cast
/usr/bin/hezarfen-cast
/usr/share/applications/hezarfen-cast.desktop
/usr/share/icons/hicolor/scalable/apps/hezarfen-cast*.svg
/usr/share/dbus-1/services/org.hezarfen.Cast1.service
%{_userunitdir}/hezarfen-daemon.service
%{_userunitdir}/hezarfen-tray.service
/usr/share/doc/hezarfen-cast
