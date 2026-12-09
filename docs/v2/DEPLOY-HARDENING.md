# v2 deploy hardening

What the two images and the compose file do to limit damage, how to check it, and what to refresh. It closes the
infrastructure findings of `docs/v2/SECURITY-AUDIT.md` (SA-01, SA-02, SA-13, SA-14, SA-17, SA-18) and backlog item B13.

## Images

| | frontend | api |
|---|---|---|
| Base | `nginxinc/nginx-unprivileged:1.30-alpine@sha256:f5116ed4...` (build stage `node:22.23-alpine@sha256:4e5e4d77...`) | `python:3.12-slim@sha256:5b5fe805...`, two stages |
| User | uid 101 (`nginx`), port 5182 | uid 1000 (`app`), port 8022 |
| Build-time patching | `apk upgrade` (after unpinning `nginx=` in `/etc/apk/world`, which the base pins), curl and the five optional nginx modules removed | `apt-get upgrade`; pip, setuptools, wheel and `ensurepip` removed; uv and its cache stay in the build stage |
| Size | 105 MB | 816 MB (the audit measured 353 MB of uv cache in the old image) |

Both services run with `read_only: true`, `cap_drop: [ALL]`, `security_opt: [no-new-privileges:true]` and a `tmpfs` on
`/tmp` (compose, `x-hardening`). The writable paths are explicit: frontend `/tmp` only (pid file, temp dirs, and the
`real_ip` snippet, which `/etc/nginx/snippets/real-ip.conf` links into `/tmp`); api `/tmp`, the approval outbox and
fastembed cache volumes, and the `data/spend` and `SPEND.md` bind mounts. postgres (uid 70) and redis (uid 999) run
the same way, with tmpfs on `/tmp` and `/run/postgresql` for postgres. Pass `--pull` when you build, and bump the
digests on a schedule: `docker buildx imagetools inspect <image:tag>` prints the current one. Change the tag and the
digest together.

`apk upgrade` and `apt-get upgrade` make a rebuild depend on the day it runs. That is the intent (fixes land without
a digest bump), and the CI trivy job is what catches a regression.

### Vulnerability scan (trivy 0.77.0, official `aquasec/trivy@sha256:6c905f47...`, HIGH and CRITICAL, 2026-12-08)

| Image | Before (audit) | After |
|---|---|---|
| frontend | 8 CRITICAL, 91 HIGH, all fixable | 0 CRITICAL, 0 HIGH |
| api | 54 HIGH (7 fixable) | 0 fixable, 47 HIGH rows left |

The 47 remaining api rows are 11 unique CVEs in Debian 13 packages for which Debian has published no fixed version
(util-linux family: bsdutils, libblkid1, libmount1, libsmartcols1, libuuid1, liblastlog2-2, mount, login, util-linux;
and libsqlite3-0, libncursesw6, libtinfo6, ncurses-base, ncurses-bin, libsystemd0, libudev1, libacl1, perl-base).
None is reachable from the app (no shell is exposed, the app uses none of these programs, and it runs as uid 1000
without capabilities). The CI job runs with `--ignore-unfixed`, so they do not fail it; they fail it the day a fix
appears. A distroless or Chainguard Python base would remove most of them; not done here (larger change).

## nginx (`frontend/nginx.conf`, `frontend/security-headers.conf`)

- Headers on every response, error pages included: Content-Security-Policy (`default-src 'self'`, no inline script or
  style, `object-src 'none'`, `base-uri 'none'`, `frame-ancestors 'none'`), `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Permissions-Policy` (camera, microphone, geolocation,
  payment, usb off), `Cross-Origin-Opener-Policy: same-origin`.
- HSTS is sent only when the request came over TLS: directly (`$scheme`) or through an outer proxy that sets
  `X-Forwarded-Proto: https`. The container itself speaks plain HTTP, so on `http://127.0.0.1:5182` there is no HSTS.
  A TLS terminator in front must set `X-Forwarded-Proto` (and `P2V2_NGINX_REAL_IP_FROM`, see the README).
- `server_tokens off`; `client_max_body_size 64k`; header/body timeouts 10 s, `send_timeout` 30 s, keep-alive 30 s,
  header buffers 4 x 8k; proxy connect 5 s, send 30 s, read 120 s (`/api/`) and 3600 s (`/ws/`).
- `/ws/` forwards an `Upgrade` header only when it is `websocket` (SA-14); other values are dropped.
- `/api/v1/(approvals|admin|metrics)` stay 404 (a regex location, which beats the `/api/` prefix).
- If the app ever loads a script, font or image from another origin, the CSP has to change on purpose. A CSP check
  in Chromium against the built app reports no violation, and the e2e suite passes under it.

## Compose model mount

`P2V2_GUARD_MODEL_DIR` is the host folder of the Wolf model. The shared file has no machine-specific default: the
fallback is `./data/models/wolf_defender_small` inside the checkout, so `docker compose config -q` is valid on any
host, CI included, and `up` stops with "bind source path does not exist" until the model is there (the app itself
also refuses to start without a valid model). On the Windows dev machine, add
`P2V2_GUARD_MODEL_DIR=G:/datasets/p2/_models/wolf_defender_small` to `.env` (guidance in `.env.example`). On Linux use
an absolute path, for example `/srv/models/wolf_defender_small`, and make `data/spend` writable by uid 1000.

## CI (`.github/workflows/security-v2.yml`)

`nginx` builds the image and asserts the headers, HSTS behaviour, the admin-path 404s, the 413 on an oversized body
and uid 101, with the same flags compose uses. `trivy` builds both images and fails on a fixable HIGH or CRITICAL.
`gitleaks` scans the whole history. `pip-audit` audits the locked runtime requirements. `npm-audit` runs
`npm audit --omit=dev --audit-level=high`. `actionlint` lints the workflows. Actions are pinned by commit SHA, the
tool images by digest, and checkouts use `persist-credentials: false`. Run actionlint locally with
`docker run --rm -v "$PWD:/repo:ro" -w /repo rhysd/actionlint@sha256:b1934ee5... -color`.

## Not done

- A running `postgres` and `redis` were left on their old containers (another session was using them); they pick up the
  digest pins and hardening on the next `docker compose up -d`. Both were started hardened in isolation and work.
- TLS inside compose, Redis auth and the Postgres dev credentials (SA-04, SA-05) are application and deployment
  decisions, not image settings.
