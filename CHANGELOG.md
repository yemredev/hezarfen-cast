# Changelog

All notable changes to Hezarfen Cast are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).
The versioned public interface is: the `org.hezarfen.Cast1` D-Bus API, command-line
flags, files under `~/.config/hezarfen-cast/`, the browser receiver URL scheme and
the systemd unit names.

## [Unreleased]

## [1.2.5] - 2027-01-02

### Fixed
- **Fullscreen and maximized windows jumped from the TV to the main monitor in Extend mode (Deepin):** They now stay on the TV and fill it. Maximizing again restores the window, and leaving fullscreen returns it to its place on the TV. Windows opened while the mouse is on the TV open there too.
- **Windows placed on the 2nd Screen window were missing on the TV:** Where no virtual monitor can be created, DLNA and other non-WebRTC casts showed only the empty wallpaper. They now show the windows on top of it too. Thanks to @Gabo-Tech for pointing this out in #2.

## [1.2.4] - 2026-12-25

### Fixed
- **Monitors went black while dragging windows in Extend mode (regression in 1.2.3):** 1.2.3 turned desktop effects off during Extend, and Deepin's KWin then blacks out every monitor during a drag. Effects now stay on, and the app draws the windows of the virtual monitor itself. Title bars drawn by KWin appear there as a plain bar without text or buttons.

## [1.2.3] - 2026-12-25

### Fixed
- **Android TV / Chromecast casts always failed with older pychromecast:** The daemon passed no model name, which crashes pychromecast 0.7.x (shipped by Debian and Deepin) before it connects.
- **Slow Android TV boxes dropped mid-connect:** The receiver app can take over 30 seconds to open. The daemon gave up after 8.5 seconds and its fallback cancelled the pending launch. It now waits up to 45 seconds.
- **False "casting" status:** The Chromecast fallback reported success even when the TV never started playing.
- **Black second screen in Extend mode on Deepin:** KWin there ignores the virtual monitor, so it stayed black and windows stopped at its edge. It now shows your wallpaper, and windows dragged onto it stay there. Desktop effects pause while Extend is on. Maximized and fullscreen windows still open on a real monitor; use Mirror for those.

## [1.2.2] - 2026-12-25

### Fixed
- **Update notifications never appeared:** The daemon never stored its D-Bus name, so sending the notification, its "Update Now" button and the screensaver lock during casts all failed silently.
- **Deepin Dock plugin crashed during updates:** The installer overwrote the plugin file while the Dock was using it; it now replaces the file instead.

## [1.2.1] - 2026-12-25

### Fixed
- **AMD GPU encoding was never selected for WebRTC:** The encoder probe used a 64x64 frame, which AMD VCN rejects (minimum 128x128), so casts silently fell back to CPU `x264enc`. The probe now uses 640x480.
- **Stutter from locally dropped packets:** Keyframe bursts could overflow the default ~208 KB UDP send buffer. The daemon now raises `SO_SNDBUF` on its UDP sockets (capped by `net.core.wmem_max`).

### Changed
- The `x264enc` fallback now applies the same per-quality buffer limit as the hardware encoders, for smaller keyframes.

## [1.2.0] - 2026-12-23

### Added
- **SHA-256 Verified In-App & Auto-Updater:** Added `install_update()` to `daemon/hezarfen_updater.py`, `InstallUpdate` / `SetAutoUpdateEnabled` D-Bus methods, `hezarfen-cast --update` CLI flag, and **Auto-Update When Idle** toggle in the tray menu. Every download is verified against `SHA256SUMS.txt` (`hmac.compare_digest`), tarballs reject path traversal / escaping symlinks, and active casts are never interrupted.
- **Desktop Screensaver & Screen Wake Lock:** Daemon inhibits `org.freedesktop.ScreenSaver` during active casts (`UnInhibit` on stop), and the browser receiver acquires `navigator.wakeLock` so long mirroring sessions do not blank or drop.

### Fixed
- **Long-Session Disconnects ("kicked out after a while"):** Fixed premature idle teardown caused by WebRTC `counted` session asymmetry, a 5.5-second idle timer, missing `last_web_poll_ts` heartbeats on `/api/status` & `/api/webrtc/stats`, and PipeWire audio sink suspension during silence in WebRTC mode (`ensure_audio_keepalive()` now runs for all audio-enabled casts).
- **Resilient WebRTC / MSE Recovery:** Increased GStreamer ICE `DISCONNECTED` tolerance to 12 seconds with generation cancellation, added browser receiver freeze detection (12s decoded-frame watchdog), exponential reconnect backoff, and MSE `QuotaExceededError` buffer trimming.

### Changed
- Updated repository URLs from `jigerdev/hezarfen-cast` to `yemredev/hezarfen-cast` (both prefixes remain accepted for backward compatibility).

## [1.1.0] - 2026-12-23

### Added
- **Hybrid Empty 2nd Screen (Extend Display):** Replaced the hidden-workspace approach with a two-tier virtual 2nd display (`daemon/hezarfen_virtual_display.py`). First tries activating a real XRandR virtual/disconnected output (`xrandr --listmonitors` verified, with stale-output cleanup on startup); if the GPU/KMS driver rejects disconnected outputs, falls back cleanly to a visible, keep-below 2nd screen canvas on the active workspace.
- **Escalating Update Reminders:** Added `daemon/hezarfen_updater.py` checking GitHub `/releases/latest` with `ETag` caching and `org.freedesktop.Notifications` action buttons (`15m` initial reminder -> `30m` on first dismissal -> `1h` on subsequent dismissals; opt-out via tray menu or `HEZARFEN_DISABLE_UPDATE_CHECK=1`).
- **Single Version Source & CLI Flag:** Added root `VERSION` file, `hezarfen-cast --version`, and `GetState.version`.
- **Project Governance:** Added `CHANGELOG.md`, `ROADMAP.md`, `SECURITY.md`, GitHub Issue Forms, and Dependabot configuration for GitHub Actions.

### Changed
- Universal GTK3 tray now includes a **Mirror Screen / 2nd Screen (Extend)** mode switcher, in-window update banner, manual update check, and reminder toggle.
- Deepin 25 Dock popup applet displays an inline update banner and active 2nd-screen backend status.
- Release workflow builds RPM packages on `fedora:latest`, extracts release notes from `CHANGELOG.md`, publishes via draft -> upload -> publish (ready for immutable releases), and uses `actions/checkout@v6`.
- Container image (`Dockerfile`) now includes `x11-xserver-utils` (`xrandr`) and `VERSION`.

## [1.0.1] - 2026-12-16

### Fixed
- Hardware encoders (`vah264enc`, `nvh264enc`) are now tested with a one-frame pipeline before use; systems where they fail fall back cleanly to `x264enc`.
- FFmpeg error output is drained in the background, so long casts no longer stall; stopped helper processes are cleaned up.
- The browser receiver recovers from network congestion without corrupting video.
- Chromecast works with both pychromecast 9.x and 14.x or later.
- TV brand detection no longer mistakes other names for LG.
- Deepin Dock plugin: error replies from the service are read correctly, labels are always shown as plain text, and checking the service no longer blocks the dock.
- Added the missing `xrandr` (`x11-xserver-utils`) dependency.

### Changed
- The tray runs as a single instance and brings the existing window to the front.
- The tray reconnects automatically after the service restarts and saves its settings safely (`0600`).
- systemd services run with `NoNewPrivileges` and `LockPersonality`.
- The README was rewritten for end users.

### Security
- Removed the last wildcard CORS header (MJPEG stream).

## [1.0.0] - 2026-12-14

### Added
- `.deb`, `.rpm` and `.tar.gz` packages with SHA-256 checksums, a container image, and an automated release workflow.
- Automated security regression tests.

### Fixed
- Stopping a cast now stops it for good; receivers no longer restart capture.

### Security
- Every cast uses a unique session token; while idle, all capture endpoints are locked.
- `Host` and `Origin` headers are validated; wildcard CORS was removed.
- Stream segments are stored in a private runtime directory and never follow symlinks.
- Manually added devices and device descriptions are limited to the local network, and redirects are not followed.
- System audio capture never falls back to the microphone.
- Pairing keys are written atomically with `0600` permissions.
- The installer builds the Deepin Dock plugin in a private temporary directory.

[Unreleased]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.5...HEAD
[1.2.5]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.4...v1.2.5
[1.2.4]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.3...v1.2.4
[1.2.3]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.2...v1.2.3
[1.2.2]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.1...v1.2.2
[1.2.1]: https://github.com/yemredev/hezarfen-cast/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/yemredev/hezarfen-cast/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/yemredev/hezarfen-cast/compare/v1.0.1...v1.1.0
[1.0.1]: https://github.com/yemredev/hezarfen-cast/compare/v1.0.0...v1.0.1
[1.0.0]: https://github.com/yemredev/hezarfen-cast/releases/tag/v1.0.0
