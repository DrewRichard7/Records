#!/usr/bin/env bash
# Fast one-command deployment of Records from a dev machine to Raspberry Pi (rpiserver).
# Syncs application code + deploy scripts, updates the uv venv, restarts records.service,
# and verifies health (/login) + RSS memory.
# When run on rpiserver itself (from the ~/projects/Records dev checkout), it deploys
# locally into ~/records without SSH.
# Deploys only a clean checkout of `main`; set DEPLOY_ALLOW_UNMERGED=1 to override.

set -euo pipefail

PI_USER="${PI_USER:-andrew}"
PI_DIR="${PI_DIR:-~/records}"
PI_PORT="${PI_PORT:-8000}"
# Candidate hostnames tried in order when PI_HOST is not set:
#   rpiserver       -> Tailscale MagicDNS (works anywhere on the tailnet)
#   rpiserver.local -> mDNS/Avahi (works on the home LAN without Tailscale)
PI_HOST_CANDIDATES="${PI_HOST_CANDIDATES:-rpiserver rpiserver.local}"
# Short hostname of the Pi; when this script runs there, deploy locally instead of over SSH.
PI_LOCAL_HOSTNAME="${PI_LOCAL_HOSTNAME:-rpiserver}"

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "${ROOT_DIR}"

# Ship only what has been merged: production should never run uncommitted or branch work.
if [[ "${DEPLOY_ALLOW_UNMERGED:-0}" != "1" ]]; then
  branch="$(git rev-parse --abbrev-ref HEAD 2>/dev/null || true)"
  if [[ "${branch}" != "main" || -n "$(git status --porcelain 2>/dev/null)" ]]; then
    echo "error: deploy from a clean, up-to-date checkout of main (on '${branch:-?}'${branch:+, tree may be dirty})." >&2
    echo "  git switch main && git pull, or set DEPLOY_ALLOW_UNMERGED=1 to override." >&2
    exit 1
  fi
fi

this_host="$(uname -n)"
DEPLOY_LOCAL=0
if [[ -z "${PI_HOST:-}" && "${this_host%%.*}" == "${PI_LOCAL_HOSTNAME}" ]]; then
  DEPLOY_LOCAL=1
fi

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

if [[ "${DEPLOY_LOCAL}" == "0" && -z "${PI_HOST:-}" ]]; then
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
if [[ -t 0 ]]; then
  SSH_OPTS=()
  RSYNC_OPTS=(-avzR)
else
  SSH_OPTS=(-o BatchMode=yes)
  RSYNC_OPTS=(-avzR -e "ssh -o BatchMode=yes")
fi

if [[ "${DEPLOY_LOCAL}" == "1" ]]; then
  # On the Pi itself: rsync into the local deploy dir and run step 2 with local bash.
  LOCAL_DEPLOY_DIR="${PI_DIR/#\~/${HOME}}"
  dest_real="$(cd "${LOCAL_DEPLOY_DIR}" 2>/dev/null && pwd -P || echo "${LOCAL_DEPLOY_DIR}")"
  if [[ "${dest_real}/" == "${ROOT_DIR}/"* || "${ROOT_DIR}/" == "${dest_real}/"* ]]; then
    echo "error: deploy dir ${dest_real} overlaps this checkout ${ROOT_DIR}." >&2
    echo "  Run from the dev checkout (~/projects/Records) with PI_DIR pointing at ~/records." >&2
    exit 1
  fi
  mkdir -p "${LOCAL_DEPLOY_DIR}"
  TARGET_LABEL="this machine (${LOCAL_DEPLOY_DIR})"
  RSYNC_OPTS=(-avR)
  RSYNC_DEST="${LOCAL_DEPLOY_DIR}/"
  RUN_ON_TARGET=(bash -s --)
else
  TARGET_LABEL="${PI_HOST}"
  RSYNC_DEST="${PI_HOST}:${PI_DIR}/"
  RUN_ON_TARGET=(ssh ${SSH_OPTS[@]+"${SSH_OPTS[@]}"} "${PI_HOST}" bash -s --)
fi
echo "=== Deploy target: ${TARGET_LABEL} ==="

echo "=== 1. Syncing Records app and deploy files to ${RSYNC_DEST} ==="
# Never ship local secrets or dev runtime data. Excluded paths are also protected from
# --delete on the Pi (no --delete-excluded), so nothing excluded here is removed remotely.
# README.md is included because pyproject.toml sets `readme = "README.md"` for hatchling.
rsync "${RSYNC_OPTS[@]}" --delete \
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
  src/ pyproject.toml uv.lock .python-version README.md LICENSE deploy/ "${RSYNC_DEST}"

echo "=== 2. Updating venv and restarting records.service on ${TARGET_LABEL} ==="
"${RUN_ON_TARGET[@]}" "${PI_DIR}" "${PI_PORT}" <<'REMOTE'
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

echo "OK: Records deployed and healthy on ${TARGET_LABEL}!"
