#!/usr/bin/env bash
# Logical backup of the Neon database: pg_dump, encrypt with age, upload to R2, write a manifest.
#
# Usage: scripts/ops/backup.sh [nightly|weekly|monthly]
# Required env: DATABASE_URL_DIRECT, AGE_RECIPIENT, plus storage variables (see lib.sh).
# The pg_dump major version must equal the server major version.
set -euo pipefail

kind="${1:-nightly}"
case "$kind" in
  nightly|weekly|monthly) ;;
  *) echo "usage: backup.sh [nightly|weekly|monthly]" >&2; exit 2 ;;
esac

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/ops/lib.sh
source "$script_dir/lib.sh"

: "${DATABASE_URL_DIRECT:?DATABASE_URL_DIRECT is required}"
: "${AGE_RECIPIENT:?AGE_RECIPIENT is required}"
for cmd in pg_dump psql age sha256sum; do require_command "$cmd"; done
require_storage_env
check_pg_versions "$DATABASE_URL_DIRECT"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
stamp="$(date -u +%Y%m%dT%H%M%SZ)"
base="backups/${kind}/${stamp}"

# Every run finished before this point has all of its rows committed before pg_dump starts.
safe_run_id="$(psql "$DATABASE_URL_DIRECT" -Atc \
  'SELECT coalesce(max(run_id), 0) FROM ingestion_run WHERE finished_at IS NOT NULL')"
digest="$(psql "$DATABASE_URL_DIRECT" -Atq -v safe_run_id="$safe_run_id" -f "$script_dir/sql/digest.sql")"
rows="${digest%%|*}"
hash="${digest##*|}"
log "digest computed: safe_run_id=$safe_run_id rows=$rows"

pg_dump --format=custom --no-owner --no-privileges --file "$work/db.dump" "$DATABASE_URL_DIRECT"
age --recipient "$AGE_RECIPIENT" --output "$work/db.dump.age" "$work/db.dump"

sha="$(sha256sum "$work/db.dump.age" | cut -d' ' -f1)"
bytes="$(stat -c %s "$work/db.dump.age")"
pg_major="$(pg_dump --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"

cat > "$work/manifest.json" <<JSON
{
  "created_at": "$started",
  "kind": "$kind",
  "pg_major": "$pg_major",
  "safe_run_id": "$safe_run_id",
  "observation_rows": "$rows",
  "observation_digest": "$hash",
  "dump_sha256": "$sha",
  "dump_bytes": "$bytes"
}
JSON

store_put "$work/db.dump.age" "${base}.dump.age"
store_put "$work/manifest.json" "${base}.manifest.json"

remote_bytes="$(store_size "${base}.dump.age")"
if [[ "$remote_bytes" != "$bytes" ]]; then
  fail "uploaded size $remote_bytes does not match local size $bytes for ${base}.dump.age"
fi
log "backup complete: key=${base}.dump.age bytes=$bytes rows=$rows"
