#!/usr/bin/env bash
# Records ad-hoc online SQLite + uploads backup script.
# Safe to run while Records is live (uses SQLite's online backup API, never raw cp of DB/WAL files).
# Note: on rpiserver, nightly off-host backups are handled by the host-owned `homelab-backup`
# restic job, so no per-app systemd backup timer is needed there.

set -euo pipefail
umask 077

RECORDS_DATA_DIR="${RECORDS_DATA_DIR:-/var/lib/records}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/records}"
KEEP_DAYS="${KEEP_DAYS:-14}"

DB_PATH="${RECORDS_DATA_DIR}/records.db"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
WORK_DIR="$(mktemp -d)"
ARCHIVE_PATH="${BACKUP_DIR}/records-backup-${TIMESTAMP}.tar.gz"
SHA_PATH="${ARCHIVE_PATH}.sha256"

cleanup() {
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

if [[ ! -f "${DB_PATH}" ]]; then
  echo "ERROR: SQLite database not found at ${DB_PATH}" >&2
  exit 1
fi

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

# 1. Atomic online SQLite backup + integrity verification
# Uses sqlite3 CLI when present, falling back to Python stdlib sqlite3 (mode=ro URI).
if command -v sqlite3 >/dev/null 2>&1; then
  sqlite3 -init /dev/null "${DB_PATH}" ".timeout 5000" ".backup '${WORK_DIR}/records.db'"
  INTEGRITY="$(sqlite3 -batch -init /dev/null "${WORK_DIR}/records.db" "PRAGMA integrity_check;")"
  if [[ "${INTEGRITY}" != "ok" ]]; then
    echo "ERROR: SQLite integrity_check failed: ${INTEGRITY}" >&2
    exit 1
  fi
else
  python3 - "${DB_PATH}" "${WORK_DIR}/records.db" <<'PY'
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote

src_path = Path(sys.argv[1]).resolve()
src_uri = f"file:{quote(str(src_path), safe='/')}?mode=ro"
src = sqlite3.connect(src_uri, uri=True, timeout=5.0)
dst = sqlite3.connect(sys.argv[2])
try:
    src.backup(dst)
    rows = dst.execute("PRAGMA integrity_check").fetchall()
    if rows != [("ok",)]:
        print(f"ERROR: SQLite integrity_check failed: {rows!r}", file=sys.stderr)
        sys.exit(1)
finally:
    dst.close()
    src.close()
PY
fi

# 2. Copy uploaded attachments if present
if [[ -d "${RECORDS_DATA_DIR}/uploads" ]]; then
  cp -a "${RECORDS_DATA_DIR}/uploads" "${WORK_DIR}/uploads"
fi

# 3. Record metadata & pack with owner-only permissions (0600)
printf 'backup_utc=%s\nsource_data_dir=%s\n' "${TIMESTAMP}" "${RECORDS_DATA_DIR}" > "${WORK_DIR}/MANIFEST.txt"
tar -C "${WORK_DIR}" -czf "${ARCHIVE_PATH}" .
chmod 600 "${ARCHIVE_PATH}"

if command -v sha256sum >/dev/null 2>&1; then
  sha256sum "${ARCHIVE_PATH}" > "${SHA_PATH}"
elif command -v shasum >/dev/null 2>&1; then
  shasum -a 256 "${ARCHIVE_PATH}" > "${SHA_PATH}"
else
  echo "ERROR: neither sha256sum nor shasum found" >&2
  exit 1
fi
chmod 600 "${SHA_PATH}"

# 4. Prune old backups beyond KEEP_DAYS
if [[ "${KEEP_DAYS}" =~ ^[0-9]+$ ]] && [[ "${KEEP_DAYS}" -gt 0 ]]; then
  find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'records-backup-*.tar.gz*' -mtime "+${KEEP_DAYS}" -delete
fi

echo "OK: Created Records backup ${ARCHIVE_PATH}"
