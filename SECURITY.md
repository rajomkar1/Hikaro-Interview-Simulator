# Security Policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Use GitHub's private
[security advisory](https://github.com/YOUR_GITHUB_USERNAME/hikaro-interview-simulator/security/advisories/new)
form instead. You should get a reply within a few days.

## Good to know

- Provider API keys belong only in `listener_server/.env` on the server; the desktop app never needs them.
- Set a long random `TRAINER_ADMIN_TOKEN` and, for a remote server, a `LISTENER_SERVER_TOKEN`, and use HTTPS / WSS.
- Back up `trainer/storage.key` (or set `TRAINER_ENCRYPTION_KEY`); without it encrypted profiles and logs cannot be read.
- The background code runner uses a temporary folder and a timeout but is **not a sandbox**. Run it only on a
  dedicated practice PC.
