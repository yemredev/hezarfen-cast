# Security Policy

## Supported versions
Only the latest release receives security fixes.

## Reporting a vulnerability
Please do not open a public issue. Report privately through
[GitHub private vulnerability reporting](https://github.com/jigerdev/hezarfen-cast/security/advisories/new).
Include the version (`hezarfen-cast --version`), your distribution and the steps to
reproduce. You will get a reply within 7 days. Fixes are announced in the Security
section of [CHANGELOG.md](CHANGELOG.md).

## Scope
Hezarfen Cast runs a streaming server on your local network (TCP port 8989 by
default). Capture endpoints are locked unless a cast is active and require a
per-session token. Anything that lets another device view your screen, hear your
audio or control the service without that token is in scope.
