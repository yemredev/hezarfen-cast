# Roadmap

This page shows direction, not dates or promises. What goes into each release is
tracked in [milestones](https://github.com/yemredev/hezarfen-cast/milestones);
what already shipped is in [CHANGELOG.md](CHANGELOG.md).

_Last reviewed: 2026-12-23_

## Now
- Hardening: verified encryption (TOFU pin) for TV control connections, no silent fallback to unencrypted connections, and steadier stream restarts.
- Daemon settings persistence and synchronous state across the GTK3 tray and Deepin Dock.

## Next
- Wayland support through the XDG Desktop Portal (`ScreenCast`) and PipeWire (`pipewiresrc`).
- Multi-GPU VA-API (`renderD*`) selection and runtime encoder fallback.
- Native distribution channels (AUR `PKGBUILD`, Fedora COPR) so updates arrive through your system package manager.
- Turkish and English localization (`gettext`) for the GTK3 tray and browser receiver.

## Later
- Flatpak package on Flathub.
- Optional 4K 30 FPS profile on capable hardware, falling back to 1080p 60 FPS automatically.
- Adaptive quality under weak Wi-Fi and a modern Chromecast receiver.

## Not planned
- Telemetry or usage tracking.
- Unverified/unsigned binary patching (official upgrades always verify `SHA256SUMS.txt` from GitHub Releases or come from your system package manager).
- Versions for other desktop operating systems.

Have an idea? Open a
[feature request](https://github.com/yemredev/hezarfen-cast/issues/new?template=feature_request.yml).
