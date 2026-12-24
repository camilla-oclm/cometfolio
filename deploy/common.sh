# shellcheck shell=bash
# Shared by deploy-to-pi.sh and restore-on-pi.sh (sourced, not run).
# Remote commands are fixed strings: ~ and $(...) in them are meant to be
# expanded by the Pi's shell, not here.
# The caller sets PI and (optionally) DRY_RUN=1. With DRY_RUN=1 the helpers
# below print what they would do and never start ssh.

SSH_OPTS=(-o BatchMode=yes -o ConnectTimeout=15)

is_dry() { [ "${DRY_RUN:-0}" = "1" ]; }

# remote 'command' : run one command on the Pi (the string is parsed by the
# Pi's shell, so ~ expands there; callers pass fixed strings only).
remote() {
  if is_dry; then
    echo "  [dry-run] ssh $PI: $1"
  else
    ssh "${SSH_OPTS[@]}" "$PI" "$1"
  fi
}

# remote_stdin 'command' 'stdin text' : same, with text fed to its stdin.
remote_stdin() {
  if is_dry; then
    echo "  [dry-run] ssh $PI: $1   (with this on stdin:)"
    printf '%s\n' "$2" | sed 's/^/      | /'
  else
    printf '%s\n' "$2" | ssh "${SSH_OPTS[@]}" "$PI" "$1"
  fi
}

# health_wait : wait up to 30 s for the app on the Pi to answer /api/health.
health_wait() {
  remote 'for i in $(seq 1 30); do if curl -fs -o /dev/null http://127.0.0.1:8000/api/health; then exit 0; fi; sleep 1; done; exit 1'
}
