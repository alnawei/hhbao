#!/usr/bin/env bash
set -euo pipefail

DUMP_FILE=""
DEFAULT_DB="${POSTGRES_DB:-hhbao}"
TARGET_DB="$DEFAULT_DB"
MODE="docker"
CONTAINER="${POSTGRES_CONTAINER:-hhbao-postgres}"
DB_USER="${POSTGRES_USER:-hhbao}"
CREATE_DB=false
DROP_EXISTING=false
VERIFY_CHECKSUM=false
ASSUME_YES=false

usage() {
  cat <<'EOF'
Usage: scripts/restore_db.sh --dump-file <path> [options]

Options:
  --dump-file <path>      Path to .dump archive created by backup_db.sh (required)
  --target-db <name>      Target database name (default: $POSTGRES_DB or hhbao)
  --mode docker|direct    Execution mode (default: docker)
  --container <name>      Postgres container name in docker mode (default: hhbao-postgres)
  --user <name>           Database user (default: $POSTGRES_USER or hhbao)
  --create-db             Create target database if it does not exist
  --drop-existing         Drop and recreate target database before restoring
  --verify-checksum       Require and verify <dump-file>.sha256 before restoring
  --yes                   Confirm destructive --drop-existing on default database
  -h, --help              Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --dump-file) DUMP_FILE="$2"; shift 2 ;;
    --target-db) TARGET_DB="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --user) DB_USER="$2"; shift 2 ;;
    --create-db) CREATE_DB=true; shift 1 ;;
    --drop-existing) DROP_EXISTING=true; shift 1 ;;
    --verify-checksum) VERIFY_CHECKSUM=true; shift 1 ;;
    --yes) ASSUME_YES=true; shift 1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ -z "$DUMP_FILE" || ! -f "$DUMP_FILE" ]]; then
  echo "Error: --dump-file must point to an existing file" >&2
  exit 2
fi

if [[ "$MODE" != "docker" && "$MODE" != "direct" ]]; then
  echo "Invalid --mode: $MODE (expected docker or direct)" >&2
  exit 2
fi

if ! [[ "$TARGET_DB" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "Invalid --target-db: $TARGET_DB (only letters, digits, underscore allowed)" >&2
  exit 2
fi

if [[ "$DROP_EXISTING" == "true" && "$TARGET_DB" == "$DEFAULT_DB" && "$ASSUME_YES" != "true" ]]; then
  echo "Refusing to drop default database '${TARGET_DB}' without --yes confirmation." >&2
  exit 1
fi

CHECKSUM_FILE="${DUMP_FILE}.sha256"
if [[ "$VERIFY_CHECKSUM" == "true" && ! -f "$CHECKSUM_FILE" ]]; then
  echo "Error: checksum file missing: ${CHECKSUM_FILE}" >&2
  exit 1
fi
if [[ -f "$CHECKSUM_FILE" ]]; then
  DUMP_DIR="$(dirname "$DUMP_FILE")"
  CHECKSUM_BASE="$(basename "$CHECKSUM_FILE")"
  (
    cd "$DUMP_DIR"
    sha256sum -c "$CHECKSUM_BASE"
  )
fi

run_psql_scalar() {
  local db="$1"
  local sql="$2"
  if [[ "$MODE" == "docker" ]]; then
    docker exec -i "$CONTAINER" psql -U "$DB_USER" -d "$db" -v ON_ERROR_STOP=1 -tAc "$sql"
  else
    psql -U "$DB_USER" -d "$db" -v ON_ERROR_STOP=1 -tAc "$sql"
  fi
}

if [[ "$DROP_EXISTING" == "true" ]]; then
  run_psql_scalar "postgres" "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '${TARGET_DB}' AND pid <> pg_backend_pid();" > /dev/null
  run_psql_scalar "postgres" "DROP DATABASE IF EXISTS \"${TARGET_DB}\";" > /dev/null
  run_psql_scalar "postgres" "CREATE DATABASE \"${TARGET_DB}\" ENCODING 'UTF8';" > /dev/null
elif [[ "$CREATE_DB" == "true" ]]; then
  EXISTS="$(run_psql_scalar "postgres" "SELECT 1 FROM pg_database WHERE datname = '${TARGET_DB}';" | tr -d '[:space:]')"
  if [[ "$EXISTS" != "1" ]]; then
    run_psql_scalar "postgres" "CREATE DATABASE \"${TARGET_DB}\" ENCODING 'UTF8';" > /dev/null
  fi
fi

if [[ "$MODE" == "docker" ]]; then
  docker exec -i "$CONTAINER" pg_restore \
    -U "$DB_USER" \
    --no-owner \
    --no-privileges \
    --exit-on-error \
    -d "$TARGET_DB" < "$DUMP_FILE"
else
  pg_restore \
    -U "$DB_USER" \
    --no-owner \
    --no-privileges \
    --exit-on-error \
    -d "$TARGET_DB" \
    "$DUMP_FILE"
fi

ALEMBIC_VER="$(run_psql_scalar "$TARGET_DB" "SELECT version_num FROM alembic_version LIMIT 1;" | tr -d '[:space:]')"
TABLE_COUNT="$(run_psql_scalar "$TARGET_DB" "SELECT count(*) FROM pg_tables WHERE schemaname = 'public';" | tr -d '[:space:]')"

if [[ -z "$ALEMBIC_VER" ]]; then
  echo "Post-restore check failed: alembic_version is empty in ${TARGET_DB}" >&2
  exit 1
fi

if ! [[ "$TABLE_COUNT" =~ ^[0-9]+$ ]] || [[ "$TABLE_COUNT" -lt 28 ]]; then
  echo "Post-restore check failed: expected >= 28 tables in ${TARGET_DB}, got ${TABLE_COUNT}" >&2
  exit 1
fi

echo "RESTORE_OK target_db=${TARGET_DB} alembic_version=${ALEMBIC_VER} table_count=${TABLE_COUNT}"
