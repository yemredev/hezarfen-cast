<p align="center">
  <img src="assets/hezarfen-cast.svg" alt="Hezarfen Cast Logo" width="88" height="88" />
</p>

<h1 align="center">Hezarfen Cast</h1>

<p align="center">
  <strong>Mirror your Linux desktop and audio to any Smart TV or browser — smoothly at 1080p 60 FPS.</strong>
</p>

<p align="center">
  <a href="https://github.com/yemredev/hezarfen-cast/releases/latest"><img src="https://img.shields.io/github/v/release/yemredev/hezarfen-cast?color=0081ff&label=Release" alt="Latest Release" /></a>
  <img src="https://img.shields.io/badge/License-GPLv3-blue.svg" alt="GPLv3 License" />
  <img src="https://img.shields.io/badge/Platform-Linux%20(X11)-orange.svg" alt="Linux Platform" />
  <img src="https://img.shields.io/badge/Transport-WebRTC%20GPU%20H.264%20%2B%20Opus-2ecc71.svg" alt="WebRTC GPU H.264" />
  <img src="https://img.shields.io/badge/Resolution-1080p60-0081ff.svg" alt="1080p60" />
</p>

<p align="center">
  <a href="#download--install">Download</a> •
  <a href="#how-to-use-3-simple-steps">How to Use</a> •
  <a href="#how-it-compares">How It Compares</a> •
  <a href="#supported-tvs--devices">Supported TVs</a> •
  <a href="#faq--troubleshooting">FAQ</a>
</p>

<p align="center">
  <strong>What's new:</strong> <a href="CHANGELOG.md">Changelog</a> · <a href="https://github.com/yemredev/hezarfen-cast/releases">All releases</a> · <a href="ROADMAP.md">Roadmap</a>
</p>

<p align="center">
  <em>Named after <strong>Hezarfen Ahmed Çelebi</strong>, the 17th-century Ottoman polymath famed for his flight across the Bosphorus — letting your Linux desktop soar wirelessly to any screen in the room.</em>
</p>

---

## Live Preview

<p align="center">
  <img src="docs/screenshots/hero-control-demo.webp" alt="Hezarfen Cast Interactive Control Window, Smart TV WebRTC Casting & Live System Tray Demo" width="880" />
</p>

### 4 Built-in System Tray Icons (`16×16` Native Alignment)

Pick the icon style that fits your desktop theme (shared across the Universal Linux Tray and Deepin 25 Dock):

<p align="center">
  <img src="docs/screenshots/tray-icons-demo.webp" alt="Hezarfen Cast Selectable System Tray Icons Animated Showcase" width="880" />
</p>

| Style ID | Preview Name | Description |
| :--- | :--- | :--- |
| `hezarfen` *(Default)* | **Hezarfen Badge** | Signature Ottoman sapphire-blue badge (turns emerald green while casting) |
| `minimal` | **Minimal Monochrome** | Clean monochrome outline screen + cast arcs (turns blue while casting) |
| `wing` | **Hezarfen Wing** | Stylized aerodynamic wing / wireless broadcast arcs |
| `classic` | **Classic Monitor** | Minimalist desktop display silhouette |

Switch anytime from **Tray Icon** in the control window, right-clicking the tray icon, or running `hezarfen-cast --icon-style <hezarfen|minimal|wing|classic>`.

---

## Download & Install

Pick the easiest option for your Linux distribution:

### 1. Debian / Ubuntu / Linux Mint / Deepin (`.deb`)
Download the `.deb` package from [**Latest Release**](https://github.com/yemredev/hezarfen-cast/releases/latest) and install:
```bash
sudo apt install ./hezarfen-cast_*_all.deb
```

### 2. Fedora / RHEL / openSUSE (`.rpm`)
Download the `.rpm` package from [**Latest Release**](https://github.com/yemredev/hezarfen-cast/releases/latest) and install:
```bash
sudo dnf install ./hezarfen-cast-*.noarch.rpm
```

### 3. Arch / Manjaro / Any Distro (Auto Installer)
```bash
git clone https://github.com/yemredev/hezarfen-cast.git
cd hezarfen-cast
./install.sh
```
> **Deepin 25 (DDE) users:** Run `./install.sh --deepin-dock` to also build and enable the native `16×16` Dock tray icon and Control Center quick tile. To remove everything cleanly later, run `./uninstall.sh`.

### 4. Container Image (GHCR)
```bash
docker pull ghcr.io/jigerdev/hezarfen-cast:latest
```

---

## How to Use (3 Simple Steps)

1. **Open Hezarfen Cast** from your system tray icon or application menu (you can pin **Hezarfen Cast** to GNOME Dash, KDE Panel, XFCE, Plank, or Deepin Dock).
2. **Choose what to share:** Select your main display, an external monitor, all screens combined, or a single application window, and keep **Stream System Audio to TV** enabled.
3. **Click your TV** — mirroring starts automatically.
   - **Want to mirror to a phone, tablet, laptop, or unlisted TV?** Click **Smart TV Browser Receiver** (or open **Advanced Options → Copy**) to get your private session URL (`http://<LAN_IP>:8989/?k=...`) and open it in any browser.
   - Click **Stop** (or click the active TV card again) to end mirroring immediately.

---

## Why Hezarfen Cast?

- **Smooth 1080p @ 60 FPS with Audio:** Uses your GPU's hardware H.264 encoder (AMD/Intel VA-API, NVIDIA NVENC, or low-latency x264 fallback) with synchronized **48 kHz stereo Opus audio** and packet-loss recovery (`NACK` + `PLI`).
- **Works with the TVs You Already Own:** Supports LG webOS, Android TV / Google TV / Mi Box / Chromecast, Samsung Tizen, DLNA/UPnP TVs, Miracast displays, AirPlay 1 receivers, and any modern browser.
- **No Stretched Screens:** Preserves exact aspect ratios for `16:10` laptops (`1920×1200`), ultrawide monitors, portrait displays (`1440×2560`), and single windows.
- **Private by Default:** Every cast generates a unique per-session token (`?k=...`) invalidated as soon as you click **Stop**. While idle, all capture endpoints stay locked.
- **Works Across Linux Desktops:** Universal GTK3 system tray + `.desktop` launcher (`hezarfen-cast --window` for i3/Sway/Polybar/hotkeys), plus an optional native Deepin 25 Dock C++ plugin.

---

## How It Compares

| Feature / Experience | Hezarfen Cast (Linux) | Closed-Ecosystem Desktop Cast | Proprietary PC Wireless Display | Legacy Linux Cast Tools |
| :--- | :--- | :--- | :--- | :--- |
| **Mixed-Brand Smart TV Support** | **LG webOS, Android TV / Google TV, Samsung Tizen, DLNA, Miracast & browsers** | Vendor-locked receiver hardware | Miracast-only receiver & compatible Wi-Fi chipset | Single-protocol only |
| **Zero-App Browser Receiver** *(Phones, Tablets, Any TV)* | **Built-in (`WebRTC → MSE fMP4 → JPEG`)** | Requires licensed receiver / app | No browser mode | High-lag MJPEG or none |
| **Real-Time Low-Latency Transport** | **GPU H.264 WebRTC (VA-API / NVENC / x264) + 48 kHz Opus (UDP/SRTP, NACK & PLI)** | Proprietary hardware stream (ecosystem-locked) | Wi-Fi Direct H.264 (driver & interference sensitive) | 2–6 s HTTP buffering or blurry CPU MJPEG |
| **Automatic Fallback Cascade** | **3-tier automatic (`WebRTC → MSE fMP4 → JPEG`)** | All-or-nothing | Fails if P2P handshake fails | Manual setup |
| **Non-16:9 Aspect Ratio & Window Mirroring** | **True letterbox/pillarbox (`16:10`, ultrawide, portrait, single window) + live switching** | Fixed to ecosystem scaling | Often stretches or resets display resolution | Frequent cropping / stretching |
| **Privacy, Telemetry & Security** | **Per-session token (`?k=...`), idle-locked capture, zero telemetry, auditable GPLv3 source** | Closed-source proprietary stack | Closed-source proprietary stack | Often unauthenticated LAN streams |
| **Packaging & Cost** | **Free & Open Source (GPLv3) — `.deb`, `.rpm`, `.tar.gz` & OCI container** | Proprietary hardware lock-in | Commercial OS license | Unmaintained scripts |

*Comparison evaluates architectural capabilities across common proprietary desktop casting ecosystems and open-source alternatives.*

---

## Supported TVs & Devices

| Target Device / Platform | How It Connects | Stream & Audio | Notes |
| :--- | :--- | :--- | :--- |
| **LG webOS Smart TVs** | Direct SSAP (`:3001` / `:3000`) | **WebRTC GPU H.264 + Opus** | Auto-discovered on LAN; one-time on-TV pairing prompt. |
| **Android TV / Google TV / Mi Box / Chromecast** | Google Cast (`:8009`) + DashCast | **WebRTC GPU H.264 + Opus** | Automatically falls back to live VA-API fMP4 if offline. |
| **Any Smart TV, Phone, Tablet, or PC** | Web Browser (`http://<LAN_IP>:8989/?k=...`) | **WebRTC → MSE fMP4 → JPEG** | No app needed — works in any modern browser. |
| **Samsung Tizen Smart TVs** | SmartView WebSocket (`:8002` / `:8001`) + DLNA | WebRTC / MPEG-TS H.264 + AAC | Auto-discovered on LAN. |
| **Sony, Philips, TCL, Vestel & DLNA TVs** | UPnP / DLNA AVTransport | Live MPEG-TS (H.264 + AAC) | Works on most smart TVs with DLNA enabled. |
| **Miracast TVs & Projectors** | Wi-Fi Direct P2P | NetworkManager P2P + NetworkDisplays | Filters out Wi-Fi Direct printers automatically. |
| **AirPlay 1 Receivers** | AirPlay (`:7000`) | Live VA-API HLS (`.m3u8`) | For unencrypted AirPlay 1 / HLS receivers. |

---

## FAQ & Troubleshooting

- **My TV doesn't appear in the list:** Click **Scan**, make sure your PC and TV are on the same Wi-Fi/LAN (not a guest network), and check that Avahi (`avahi-daemon`) is running. You can also enter the TV's IP under **Advanced Options**.
- **Video starts muted on my TV:** Some Smart TV browsers block unmuted autoplay until you press a remote button. Hezarfen Cast starts video right away and shows a **"Press OK / Click for Audio"** pill if needed.
- **Stuttering on weak 2.4 GHz Wi-Fi:** Switch quality from `1080p 60 FPS` to **`1080p 30 FPS`** or **`720p 60 FPS`** directly in the control window.
- **Does it work on Wayland?** Screen capture currently uses **X11** (`ximagesrc` / `x11grab`). If you are on a GNOME or KDE Wayland session, switch to an Xorg login session (Wayland support through the XDG Desktop Portal is on the [roadmap](ROADMAP.md#next)).
- **Empty 2nd Screen (Extend Display):** Switch to **2nd Screen (Extend)** in the tray or Deepin Dock. Hezarfen Cast first tries to activate a real XRandR virtual/disconnected output (verified live, with automatic cleanup when stopped); if your GPU driver blocks disconnected outputs, it falls back seamlessly to a visible 2nd-screen canvas on your current workspace (you can also enable the kernel `vkms` module for true edge-extend).
- **Update Reminders & Auto-Update:** Hezarfen Cast passively checks GitHub Releases (`ETag` cached) and reminds you every **15 minutes** when a new version is out, backing off to **30 minutes** on first dismissal and **1 hour** afterwards. Click **Update** in the window/notification (or run `hezarfen-cast --update`) to download, verify `SHA256SUMS.txt`, and upgrade cleanly — `install.sh` setups can also auto-update when idle. Zero telemetry; disable anytime from the tray menu or `HEZARFEN_DISABLE_UPDATE_CHECK=1`.
- **Tray icon doesn't show on GNOME:** Enable the **AppIndicator and KStatusNotifierItem Support** GNOME extension, or pin **Hezarfen Cast** to your Dock / bind a shortcut to `hezarfen-cast --window`.

---

<details>
<summary><strong>Under the Hood: Architecture, Firewall, Custom Port & Installer Flags</strong></summary>

### Architecture

```mermaid
flowchart LR
  X11["Linux Desktop (X11 + PipeWire/PulseAudio)"] --> GST["GStreamer GPU Pipeline (vah264enc / nvh264enc / x264enc + Opus)"]
  X11 --> FF["FFmpeg VA-API Pipeline (H.264 + AAC)"]
  GST -->|"WebRTC UDP/SRTP + NACK (~40ms)"| WR["web_receiver.html (LG webOS / Android TV / Browsers)"]
  FF -->|"MSE fMP4 (/ws-fmp4) Fallback"| WR
  FF -->|"LIVE fMP4 / MPEG-TS / HLS"| TV["Chromecast Fallback / DLNA / AirPlay"]
  DBUS["D-Bus Service (org.hezarfen.Cast1)"] --- TRAY["Universal GTK3 Tray / Deepin Dock Plugin"]
```

### Hardware GPU Auto-Detection
1. **AMD Radeon / Intel Integrated & Arc GPUs:** GStreamer `vah264enc` + FFmpeg `h264_vaapi`
2. **NVIDIA GPUs:** GStreamer `nvh264enc` (if GStreamer NVCodec plugin is installed)
3. **VMs / Software Fallback:** `x264enc` (`ultrafast` + `zerolatency`)

### Firewall & Custom Port
Allow LAN TCP port `8989` (configurable via `HEZARFEN_PORT`) and ephemeral local UDP ports for WebRTC ICE:
```bash
sudo ufw allow from 192.168.0.0/16 to any port 8989 proto tcp
```
To change the port, add `Environment=HEZARFEN_PORT=9090` to `~/.config/systemd/user/hezarfen-daemon.service` and restart the service.

### Live Logs
```bash
journalctl --user -u hezarfen-daemon.service -f
```

### `install.sh` Flags
| Flag | Effect |
| :--- | :--- |
| `--skip-deps` | Skip system package installation |
| `--deepin-dock` | Build and enable the native Deepin 25 C++ Dock plugin |
| `--no-start` | Install files & units without starting systemd services |

</details>

---

## Contributing & License

Contributions, bug reports, and pull requests (especially Wayland `pipewiresrc` portal capture and additional Smart TV engines) are warmly welcome!

Found a bug? [Open a bug report](https://github.com/yemredev/hezarfen-cast/issues/new/choose). Security issue? See [SECURITY.md](SECURITY.md). To get notified about new versions, use **Watch → Custom → Releases** on GitHub.

This project is free software licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see [LICENSE](LICENSE) for details.
