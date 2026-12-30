FROM debian:bookworm-slim

LABEL org.opencontainers.image.title="Hezarfen Cast"
LABEL org.opencontainers.image.description="Ultra-low-latency Linux screen mirroring daemon (WebRTC GPU H.264 + Opus)"
LABEL org.opencontainers.image.source="https://github.com/yemredev/hezarfen-cast"
LABEL org.opencontainers.image.licenses="GPL-3.0-or-later"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    HEZARFEN_PORT=8989

RUN apt-get update && apt-get install -y --no-install-recommends \
      python3 python3-dbus python3-gi python3-pychromecast python3-xlib python3-pil \
      gir1.2-gtk-3.0 gir1.2-gstreamer-1.0 gir1.2-gst-plugins-base-1.0 gir1.2-gst-plugins-bad-1.0 \
      gstreamer1.0-plugins-base gstreamer1.0-plugins-good gstreamer1.0-plugins-bad \
      gstreamer1.0-plugins-ugly gstreamer1.0-nice gstreamer1.0-x \
      ffmpeg avahi-utils wmctrl xdotool x11-utils x11-xserver-utils pulseaudio-utils ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /opt/hezarfen-cast
COPY VERSION ./VERSION
COPY daemon/ ./daemon/
COPY ui/ ./ui/
COPY assets/ ./assets/

EXPOSE 8989/tcp

ENTRYPOINT ["/usr/bin/python3", "/opt/hezarfen-cast/daemon/hezarfen_daemon.py"]
