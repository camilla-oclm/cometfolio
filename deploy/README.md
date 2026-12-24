# Running it on a Raspberry Pi (or any small Linux box)

The app runs as a systemd **user** service on `127.0.0.1:8000`, reached over [Tailscale](https://tailscale.com) at
`https://my-pi.example.ts.net`. `pi@my-pi` and that address stand for your own: set `PI` and `PORTFOLIO_URL`, and put your
host name in `deploy/portfolio.service`. **The app has no login, so never put it on the open internet.**

Development happens on a laptop. The Pi
runs only Python: the React SPA is **built on the laptop** and copied over (the Pi has no Node and no git).

Nothing secret is in git. The one hand-carried file is `backend/data/portfolio.db`, which holds all data
**and** the settings, including the Alpha Vantage key and the Discord webhook URL.

## Updates

Merge the PR, `git pull` the laptop checkout, then:

```bash
PI=pi@my-pi ./deploy/deploy-to-pi.sh
```

The script runs these steps in order and stops at the first failure (`set -euo pipefail`):

1. **Preflight.** The working tree is clean; after `git fetch`, HEAD equals `origin/main`;
   production is idle (`/api/orchestrator` has `running: false` and `/api/status` has `llm_busy: null`, read
   from `https://my-pi.example.ts.net`). A URL that cannot be reached is a failure, not a pass.
2. **Build** the web app here and write `backend/VERSION` (short commit hash and an ISO date; git-ignored).
3. **Back up the live database on the Pi** to `backups/predeploy-*.db` (last 10 kept), before anything is copied.
4. **Packages.** Only `backend/requirements.lock` is copied first; the current versions are saved with
   `pip freeze` to `backend/requirements.prev.txt`; then the lock is installed **in place** in the existing
   venv (no new venv: its scripts have absolute paths). If this fails the script says no code was copied and
   prints the way back.
5. **Copy** the code (never `backend/data`, `.git`, `.claude`, the venv), then the built web files. Then a
   read-only check: when the installed service unit differs from `deploy/portfolio.service` the script prints
   how to install it (see **The service unit**). It never installs it and never fails the deploy.
6. **Restart and health check** (below).

Overrides, each skipping one check: `ALLOW_DIRTY=1`, `ALLOW_UNMERGED=1`, `SKIP_BUSY_CHECK=1`.
`PORTFOLIO_URL` changes where prod is read from. `DRY_RUN=1` runs the preflight, the build and `VERSION`, then
**prints** every remote step instead of running it (no `ssh`, `rsync` or `scp` starts):

```bash
DRY_RUN=1 ./deploy/deploy-to-pi.sh
```

### The health check

After the restart the script waits up to 30 s for `curl http://127.0.0.1:8000/api/health` on the Pi, checks that
the `version` in `/api/status` equals the one just written, and that `NRestarts` has not changed 10 s later
(the service did not crash-loop). If any of this fails it prints the last 30 journal lines and the ways back,
and exits non-zero. A new migration runs on startup; the pre-deploy snapshot is its undo, **after** the old code is
back (see below). The script compares the migration files on the Pi with the ones it deploys, and prints the matching
way back.

### Ways back

**When the deploy brought a new migration**, the old code cannot open the migrated database, and a snapshot restored
under the new code is migrated again at once. So, in this order:

1. Deploy the previous commit:
   `git switch --detach <previous commit> && ALLOW_UNMERGED=1 SKIP_BUSY_CHECK=1 PI=pi@my-pi ./deploy/deploy-to-pi.sh`.
   Its health check **fails**; that is expected. (`SKIP_BUSY_CHECK`: prod isn't answering.) It also puts the old
   packages back.
2. Restore the snapshot the **failed** deploy took, by the name it printed (not the one step 1 takes):
   `CONFIRM=yes PI=pi@my-pi ./deploy/restore-on-pi.sh predeploy-<stamp>.db` (see **Restore**).
3. `git switch main`.

What was written after that snapshot is lost.

**Without a new migration:**

- **Previous packages** (the code stays as deployed):
  `ssh pi@my-pi '~/portfolio_app/backend/.venv/bin/pip install -r ~/portfolio_app/backend/requirements.prev.txt'`
  then `ssh pi@my-pi 'systemctl --user restart portfolio.service'`.
- **The database**: restore the pre-deploy snapshot, see **Restore** below.
- **The code**: check out the previous commit and deploy again (`ALLOW_UNMERGED=1`).

## Verify

The deploy script already checks the Pi's `/api/health`, the version and the restart count. By hand:

```bash
curl -fsS https://my-pi.example.ts.net/api/health          # {"status":"ok"}
curl -fsS https://my-pi.example.ts.net/api/status          # "version" = the commit just deployed
ssh pi@my-pi 'systemctl --user show portfolio.service -p NRestarts'
```

Then open `https://my-pi.example.ts.net` and check that holdings load.

## The service unit

`deploy/portfolio.service` is installed by hand: a deploy copies it to the Pi but keeps the installed one (step 5
says when they differ). When the file changes, install it, then test both addresses:

```bash
scp deploy/portfolio.service pi@my-pi:~/.config/systemd/user/portfolio.service
ssh pi@my-pi 'systemctl --user daemon-reload && systemctl --user restart portfolio.service'

curl -fsS https://my-pi.example.ts.net/api/health                  # the tailnet name: {"status":"ok"}
ssh pi@my-pi 'curl -fsS http://127.0.0.1:8000/api/health'         # the local address: {"status":"ok"}
ssh pi@my-pi 'curl -s -o /dev/null -w "%{http_code}\n" -H "Host: evil.example" http://127.0.0.1:8000/api/health'   # 400
```

**The host list.** `Environment=PORTFOLIO_ALLOWED_HOSTS=my-pi.example.ts.net,127.0.0.1,localhost` names the
Host values the app answers (port ignored, any case). Any other Host gets a 400 before anything runs,
`/api/health` included. The three names cover the browser through `tailscale serve`, scripts on the Pi
and the deploy's health check. **A wrong list locks the app out**: the browser gets 400s,
and a deploy's health check fails. The way back is to empty the line in the installed unit, reload and restart; with an
empty list the app answers every host (without the line it answers its own machine only):

```bash
ssh pi@my-pi "sed -i 's/^Environment=PORTFOLIO_ALLOWED_HOSTS=.*/Environment=PORTFOLIO_ALLOWED_HOSTS=/' ~/.config/systemd/user/portfolio.service \
  && systemctl --user daemon-reload && systemctl --user restart portfolio.service"
```

Then fix the line in `deploy/portfolio.service` and install it again as above.

## Restore

**From a local snapshot** (`predeploy-*.db`, the nightly `portfolio-*.db`, or a `.db.gz`), on the Pi's
`data/backups/`:

```bash
CONFIRM=yes PI=pi@my-pi ./deploy/restore-on-pi.sh predeploy-20261114-101500.db
```

It stops the service, runs `deploy/restore_db.py` on the Pi, starts the service and health-checks it.
`restore_db.py` refuses anything that is not a plain file in `backups/`, saves the current database to
`backups/prerestore-<stamp>.db` (so a restore can itself be undone), checks the chosen file with
`PRAGMA integrity_check`, puts it in place as `portfolio.db` and removes the stale `-wal` / `-shm` files.
It does not stop or start the service itself, so only run it by hand with the service stopped.
`DRY_RUN=1` prints the steps.

A file from the Settings page's **Download backup** button (`portfolio-backup-<stamp>.db.gz`) restores with the
same script: copy it into the Pi's backups folder first
(`scp portfolio-backup-<stamp>.db.gz pi@my-pi:portfolio_app/backend/data/backups/`), then name it, and
delete it from there afterwards (nothing prunes a `.db.gz` in that folder).

## Refresh dev data from the Pi

```bash
PI=pi@my-pi ./deploy/pull-db-from-pi.sh
```

Hot-snapshots the Pi's live DB and puts it in place of the laptop's dev DB. The local one is backed up first
through the sqlite backup API, its `-wal` / `-shm` files are removed, and nothing changes unless the download is
complete and passes an integrity check. Stop `./run.sh` first: the script refuses while the dev DB is open. The copy is real data with the stored key and webhook, and the maintenance loop
starts with any local backend, so don't leave a backend running on it for no reason.

## First-time setup

```bash
# 1. Push code + build & push the SPA (from the laptop, in the repo root)
ssh pi@my-pi 'mkdir -p ~/portfolio_app/backend/data ~/.config/systemd/user'
npm --prefix frontend ci && npm --prefix frontend run build
rsync -a --exclude '.venv' --exclude 'frontend/node_modules' --exclude '__pycache__' \
      --exclude 'backend/data' --exclude 'backend/static' --exclude '.git' --exclude '.claude' \
      ./ pi@my-pi:portfolio_app/
rsync -a --delete frontend/dist/ pi@my-pi:portfolio_app/backend/static/

# 2. venv + deps (on the Pi)
ssh pi@my-pi 'cd ~/portfolio_app/backend && python3 -m venv .venv && \
  .venv/bin/pip install -U pip && .venv/bin/pip install -r requirements.lock'

# 3. Claude Code for the AI features (on the Pi): install it to ~/.local/bin/claude, then
#    sign in with a long-lived token (lasts longer than the normal login)
ssh -t pi@my-pi 'claude setup-token'

# 4. Install + start the service (on the Pi)
scp deploy/portfolio.service pi@my-pi:~/.config/systemd/user/portfolio.service
ssh pi@my-pi 'systemctl --user daemon-reload && \
  systemctl --user enable --now portfolio.service'

# 5. Expose over Tailscale (on the Pi)
ssh pi@my-pi 'tailscale serve --bg 8000'
# If this errors on permissions, once:  sudo tailscale set --operator=pi
```

Run `loginctl enable-linger pi` once, so the service survives logout. The database is created on the first start.
