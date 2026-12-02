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
ARCHIVE_NAME="records-backup-${TIMESTAMP}.tar.gz"
WORK_DIR="$(mktemp -d)"
STAGE_DIR="${WORK_DIR}/stage"
mkdir -p "${STAGE_DIR}"

cleanup() {
  rm -rf "${WORK_DIR}"
}
trap cleanup EXIT

if [[ ! -f "${DB_PATH}" ]]; then
  echo "ERROR: SQLite database not found at ${DB_PATH}" >&2
  exit 1
fi

if [[ ! -d "${BACKUP_DIR}" ]]; then
  mkdir -p "${BACKUP_DIR}"
  chmod 700 "${BACKUP_DIR}"
fi

# 1. Atomic online SQLite backup + integrity verification via Python stdlib sqlite3
python3 - "${DB_PATH}" "${STAGE_DIR}/records.db" <<'PY'
from pathlib import Path
import sqlite3
import sys
from urllib.parse import quote

src_path = Path(sys.argv[1]).resolve()
src_uri = f"file:{quote(str(src_path), safe='/')}?mode=ro"
src = sqlite3.connect(src_uri, uri=True, timeout=5.0)
dst = sqlite3.connect(sys.argv[2])
try:
    with dst:
        src.backup(dst)
    rows = dst.execute("PRAGMA integrity_check").fetchall()
    if rows != [("ok",)]:
        print(f"ERROR: SQLite integrity_check failed: {rows!r}", file=sys.stderr)
        sys.exit(1)
finally:
    dst.close()
    src.close()
PY

# 2. Copy uploaded attachments if present
if [[ -d "${RECORDS_DATA_DIR}/uploads" ]]; then
  cp -a "${RECORDS_DATA_DIR}/uploads" "${STAGE_DIR}/uploads"
fi

# 3. Record metadata, pack, checksum (basename), and move atomically with 0600 permissions
printf 'backup_utc=%s\nsource_data_dir=%s\n' "${TIMESTAMP}" "${RECORDS_DATA_DIR}" > "${STAGE_DIR}/MANIFEST.txt"
tar -C "${STAGE_DIR}" -czf "${WORK_DIR}/${ARCHIVE_NAME}" .
chmod 600 "${WORK_DIR}/${ARCHIVE_NAME}"

if command -v sha256sum >/dev/null 2>&1; then
  (cd "${WORK_DIR}" && sha256sum "${ARCHIVE_NAME}" > "${ARCHIVE_NAME}.sha256")
elif command -v shasum >/dev/null 2>&1; then
  (cd "${WORK_DIR}" && shasum -a 256 "${ARCHIVE_NAME}" > "${ARCHIVE_NAME}.sha256")
else
  echo "ERROR: neither sha256sum nor shasum found" >&2
  exit 1
fi
chmod 600 "${WORK_DIR}/${ARCHIVE_NAME}.sha256"

mv "${WORK_DIR}/${ARCHIVE_NAME}" "${BACKUP_DIR}/${ARCHIVE_NAME}"
mv "${WORK_DIR}/${ARCHIVE_NAME}.sha256" "${BACKUP_DIR}/${ARCHIVE_NAME}.sha256"

# 4. Prune old backups beyond KEEP_DAYS
if [[ "${KEEP_DAYS}" =~ ^[0-9]+$ ]] && [[ "${KEEP_DAYS}" -gt 0 ]]; then
  find "${BACKUP_DIR}" -maxdepth 1 -type f -name 'records-backup-*.tar.gz*' -mtime "+${KEEP_DAYS}" -delete
fi

echo "OK: Created Records backup ${BACKUP_DIR}/${ARCHIVE_NAME}"
