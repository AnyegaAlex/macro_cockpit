#!/usr/bin/env bash
# Restore the newest backup into a scratch database and verify it against the backup manifest.
#
# Usage: RESTORE_CONFIRM_DESTROY=yes scripts/ops/restore-drill.sh [nightly|weekly|monthly]
# Required env: RESTORE_DATABASE_URL (direct URL of a scratch database or Neon branch),
#               AGE_IDENTITY_FILE, RESTORE_CONFIRM_DESTROY=yes, plus storage variables.
# WARNING: the public schema of RESTORE_DATABASE_URL is dropped before the restore.
set -euo pipefail

kind="${1:-nightly}"
script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/ops/lib.sh
source "$script_dir/lib.sh"

: "${RESTORE_DATABASE_URL:?RESTORE_DATABASE_URL is required}"
: "${AGE_IDENTITY_FILE:?AGE_IDENTITY_FILE is required}"
[[ "${RESTORE_CONFIRM_DESTROY:-}" == "yes" ]] || \
  fail "set RESTORE_CONFIRM_DESTROY=yes to confirm that RESTORE_DATABASE_URL will be wiped"
if [[ -n "${DATABASE_URL_DIRECT:-}" && "${DATABASE_URL_DIRECT%%\?*}" == "${RESTORE_DATABASE_URL%%\?*}" ]]; then
  fail "RESTORE_DATABASE_URL is the same as DATABASE_URL_DIRECT"
fi
for cmd in pg_restore psql age sha256sum; do require_command "$cmd"; done
require_storage_env
check_pg_versions "$RESTORE_DATABASE_URL"

work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
started_epoch="$(date +%s)"

key="$(store_latest "backups/${kind}/")"
manifest_key="${key%.dump.age}.manifest.json"
log "restoring $key"
store_get "$key" "$work/db.dump.age"
store_get "$manifest_key" "$work/manifest.json"

expected_sha="$(manifest_get dump_sha256 "$work/manifest.json")"
actual_sha="$(sha256sum "$work/db.dump.age" | cut -d' ' -f1)"
[[ -n "$expected_sha" && "$expected_sha" == "$actual_sha" ]] || \
  fail "checksum mismatch: manifest=$expected_sha actual=$actual_sha"

age --decrypt --identity "$AGE_IDENTITY_FILE" --output "$work/db.dump" "$work/db.dump.age"

psql "$RESTORE_DATABASE_URL" -v ON_ERROR_STOP=1 -q \
  -c 'DROP SCHEMA public CASCADE' -c 'CREATE SCHEMA public'
pg_restore --no-owner --exit-on-error --dbname "$RESTORE_DATABASE_URL" "$work/db.dump"

safe_run_id="$(manifest_get safe_run_id "$work/manifest.json")"
expected_rows="$(manifest_get observation_rows "$work/manifest.json")"
expected_hash="$(manifest_get observation_digest "$work/manifest.json")"
digest="$(psql "$RESTORE_DATABASE_URL" -Atq -v safe_run_id="$safe_run_id" -f "$script_dir/sql/digest.sql")"
actual_rows="${digest%%|*}"
actual_hash="${digest##*|}"
partitions="$(psql "$RESTORE_DATABASE_URL" -Atc \
  "SELECT count(*) FROM pg_inherits WHERE inhparent = 'observation'::regclass")"

if [[ "$actual_rows" != "$expected_rows" || "$actual_hash" != "$expected_hash" ]]; then
  fail "digest mismatch: expected rows=$expected_rows hash=$expected_hash, got rows=$actual_rows hash=$actual_hash"
fi
if (( partitions < 37 )); then
  fail "expected at least 37 observation partitions, found $partitions"
fi
duration="$(( $(date +%s) - started_epoch ))"
log "restore drill PASSED: key=$key rows=$actual_rows partitions=$partitions seconds=$duration"
