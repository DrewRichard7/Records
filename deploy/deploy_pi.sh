#!/usr/bin/env bash
# Fast one-command deployment of Records from a dev machine to Raspberry Pi (rpiserver).
# Syncs application code + deploy scripts, updates the uv venv, restarts records.service,
# and verifies health (/login) + RSS memory.

set -euo pipefail

PI_USER="${PI_USER:-andrew}"
PI_DIR="${PI_DIR:-~/records}"
PI_PORT="${PI_PORT:-8000}"
# Candidate hostnames tried in order when PI_HOST is not set:
#   rpiserver       -> Tailscale MagicDNS (works anywhere on the tailnet)
#   rpiserver.local -> mDNS/Avahi (works on the home LAN without Tailscale)
PI_HOST_CANDIDATES="${PI_HOST_CANDIDATES:-rpiserver rpiserver.local}"

# True if the name resolves, honoring ~/.ssh/config Host aliases (ssh -G applies HostName).
_resolves() {
  local target
  target="$(ssh -G "$1" 2>/dev/null | awk '/^hostname /{print $2; exit}')"
  target="${target:-$1}"
  if command -v python3 >/dev/null 2>&1; then
    python3 -c 'import socket,sys; socket.getaddrinfo(sys.argv[1], 22)' "${target}" >/dev/null 2>&1
  elif command -v getent >/dev/null 2>&1; then
    getent hosts "${target}" >/dev/null 2>&1
  else
    return 0 # cannot check here; let ssh report any failure
  fi
}

if [[ -z "${PI_HOST:-}" ]]; then
  read -ra _candidates <<< "${PI_HOST_CANDIDATES}"
  for candidate in "${_candidates[@]}"; do
    if _resolves "${candidate}"; then
      PI_HOST="${PI_USER}@${candidate}"
      break
    fi
  done
  if [[ -z "${PI_HOST:-}" ]]; then
    echo "error: could not resolve any of: ${PI_HOST_CANDIDATES}" >&2
    echo "  Is Tailscale up (tailscale status) or are you on the home LAN?" >&2
    echo "  Or set PI_HOST explicitly, e.g. PI_HOST=andrew@<host> ./deploy/deploy_pi.sh" >&2
    exit 1
  fi
fi
echo "=== Deploy target: ${PI_HOST} ==="

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

echo "=== 1. Syncing Records app and deploy files to ${PI_HOST}:${PI_DIR} ==="
# Never ship local secrets or dev runtime data. Excluded paths are also protected from
# --delete on the Pi (no --delete-excluded), so nothing excluded here is removed remotely.
# README.md is included because pyproject.toml sets `readme = "README.md"` for hatchling.
if [[ -t 0 ]]; then
  SSH_OPTS=()
  RSYNC_RSH_OPTS=()
else
  SSH_OPTS=(-o BatchMode=yes)
  RSYNC_RSH_OPTS=(-e "ssh -o BatchMode=yes")
fi

rsync -avzR --delete ${RSYNC_RSH_OPTS[@]+"${RSYNC_RSH_OPTS[@]}"} \
  --exclude '.venv/' \
  --exclude '**/__pycache__/' \
  --exclude '**/.pytest_cache/' \
  --exclude '**/.ruff_cache/' \
  --exclude '.env*' \
  --exclude 'uploads/' \
  --exclude 'tmp/' \
  --exclude '*.db*' \
  --exclude '*.sqlite' \
  --exclude '*.sqlite3' \
  --exclude '*.pem' \
  --exclude '*.key' \
  src/ pyproject.toml uv.lock .python-version README.md LICENSE deploy/ "${PI_HOST}:${PI_DIR}/"

echo "=== 2. Updating venv and restarting records.service on ${PI_HOST} ==="
ssh ${SSH_OPTS[@]+"${SSH_OPTS[@]}"} "${PI_HOST}" bash -s -- "${PI_DIR}" "${PI_PORT}" <<'REMOTE'
set -euo pipefail
pi_dir="$1"
pi_port="$2"
case "${pi_dir}" in
  "~") pi_dir="${HOME}" ;;
  "~/"*) pi_dir="${HOME}/${pi_dir#~/}" ;;
esac

cd "${pi_dir}"
~/.local/bin/uv sync --frozen --no-dev
chmod +x "${pi_dir}/deploy/backup.sh"
if ! sudo -n /usr/bin/systemctl restart records.service; then
  echo "ERROR: passwordless sudo restart failed; verify /etc/sudoers.d/records-deploy" >&2
  exit 1
fi

healthy=0
for _ in $(seq 1 15); do
  if curl -sf --max-time 2 "http://127.0.0.1:${pi_port}/login" >/dev/null; then
    healthy=1
    break
  fi
  sleep 1
done
if [[ "${healthy}" -ne 1 ]]; then
  echo "ERROR: Records failed health check on http://127.0.0.1:${pi_port}/login after 15s" >&2
  exit 1
fi
ps -o pid,rss,comm -p "$(systemctl show -p MainPID --value records.service)"
free -h
REMOTE

echo "OK: Records deployed and healthy on ${PI_HOST}!"
