#!/usr/bin/env bash
# Shared helpers for backup.sh and restore-drill.sh. Source this file, do not execute it.
#
# Storage backends:
#   R2 (default)        needs R2_BUCKET, R2_ENDPOINT, AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY
#   local directory     set BACKUP_LOCAL_DIR=/path. For development and script tests only.

log() {
  printf '{"ts":"%s","service":"backup","message":"%s"}\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"
}

fail() {
  log "ERROR: $*" >&2
  exit 1
}

require_command() {
  command -v "$1" >/dev/null 2>&1 || fail "required command not found: $1"
}

use_local_storage() {
  [[ -n "${BACKUP_LOCAL_DIR:-}" ]]
}

require_storage_env() {
  if use_local_storage; then
    return 0
  fi
  : "${R2_BUCKET:?R2_BUCKET is required}"
  : "${R2_ENDPOINT:?R2_ENDPOINT is required}"
  : "${AWS_ACCESS_KEY_ID:?AWS_ACCESS_KEY_ID is required}"
  : "${AWS_SECRET_ACCESS_KEY:?AWS_SECRET_ACCESS_KEY is required}"
  require_command aws
}

aws_r2() {
  AWS_DEFAULT_REGION=auto \
  AWS_REQUEST_CHECKSUM_CALCULATION=when_required \
  AWS_RESPONSE_CHECKSUM_VALIDATION=when_required \
    aws --endpoint-url "$R2_ENDPOINT" "$@"
}

# store_put FILE KEY
store_put() {
  if use_local_storage; then
    mkdir -p "$(dirname "$BACKUP_LOCAL_DIR/$2")"
    cp "$1" "$BACKUP_LOCAL_DIR/$2"
  else
    aws_r2 s3 cp "$1" "s3://$R2_BUCKET/$2" --only-show-errors
  fi
}

# store_get KEY FILE
store_get() {
  if use_local_storage; then
    cp "$BACKUP_LOCAL_DIR/$1" "$2"
  else
    aws_r2 s3 cp "s3://$R2_BUCKET/$1" "$2" --only-show-errors
  fi
}

# store_size KEY  -> bytes
store_size() {
  if use_local_storage; then
    stat -c %s "$BACKUP_LOCAL_DIR/$1"
  else
    aws_r2 s3api head-object --bucket "$R2_BUCKET" --key "$1" --query ContentLength --output text
  fi
}

# store_latest PREFIX -> key of the newest *.dump.age under PREFIX
store_latest() {
  local key
  if use_local_storage; then
    key="$(cd "$BACKUP_LOCAL_DIR" && find "$1" -name '*.dump.age' | sort | tail -1)"
  else
    key="$(aws_r2 s3api list-objects-v2 --bucket "$R2_BUCKET" --prefix "$1" \
      --query "sort_by(Contents[?ends_with(Key, '.dump.age')], &LastModified)[-1].Key" --output text)"
  fi
  if [[ -z "$key" || "$key" == "None" ]]; then
    fail "no backup found under $1"
  fi
  printf '%s\n' "$key"
}

# check_pg_versions URL: pg_dump and pg_restore must have the same major version as the server.
check_pg_versions() {
  local client_major server_major
  client_major="$(pg_dump --version | sed -E 's/[^0-9]*([0-9]+).*/\1/')"
  server_major="$(psql "$1" -Atc 'SHOW server_version_num' | cut -c1-2)"
  if [[ "$client_major" != "$server_major" ]]; then
    fail "pg_dump major version $client_major does not match server major version $server_major"
  fi
}

# manifest_get KEY FILE: read a value from the one-key-per-line manifest.
manifest_get() {
  sed -n -E "s/^ *\"$1\": *\"?([^\",]*)\"?,?$/\1/p" "$2" | head -1
}
