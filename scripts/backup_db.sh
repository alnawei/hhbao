#!/usr/bin/env bash
set -euo pipefail

OUTPUT_DIR="./backups"
MODE="docker"
CONTAINER="${POSTGRES_CONTAINER:-hhbao-postgres}"
DB_NAME="${POSTGRES_DB:-hhbao}"
DB_USER="${POSTGRES_USER:-hhbao}"
RETENTION_DAYS=""

usage() {
  cat <<'EOF'
Usage: scripts/backup_db.sh [options]

Options:
  --output-dir <dir>      Backup output directory (default: ./backups)
  --mode docker|direct    Execution mode (default: docker)
  --container <name>      Postgres container name in docker mode (default: hhbao-postgres)
  --db <name>             Database name (default: $POSTGRES_DB or hhbao)
  --user <name>           Database user (default: $POSTGRES_USER or hhbao)
  --retention-days <N>    Delete hhbao_*.dump* backups older than N days
  -h, --help              Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --output-dir) OUTPUT_DIR="$2"; shift 2 ;;
    --mode) MODE="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --db) DB_NAME="$2"; shift 2 ;;
    --user) DB_USER="$2"; shift 2 ;;
    --retention-days) RETENTION_DAYS="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$MODE" != "docker" && "$MODE" != "direct" ]]; then
  echo "Invalid --mode: $MODE (expected docker or direct)" >&2
  exit 2
fi

if ! [[ "$DB_NAME" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "Invalid database name: $DB_NAME" >&2
  exit 2
fi

if [[ -n "$RETENTION_DAYS" ]] && ! [[ "$RETENTION_DAYS" =~ ^[1-9][0-9]*$ ]]; then
  echo "Invalid --retention-days: $RETENTION_DAYS (expected positive integer)" >&2
  exit 2
fi

mkdir -p "$OUTPUT_DIR"
TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DUMP_NAME="hhbao_${TIMESTAMP}.dump"
DUMP_FILE="${OUTPUT_DIR}/${DUMP_NAME}"
CHECKSUM_FILE="${DUMP_FILE}.sha256"

if [[ "$MODE" == "docker" ]]; then
  docker exec -i "$CONTAINER" pg_dump \
    -U "$DB_USER" \
    -d "$DB_NAME" \
    --format=custom \
    --no-owner \
    --no-privileges > "$DUMP_FILE"
  docker exec -i "$CONTAINER" pg_restore --list < "$DUMP_FILE" > /dev/null
else
  pg_dump \
    -U "$DB_USER" \
    -d "$DB_NAME" \
    --format=custom \
    --no-owner \
    --no-privileges \
    -f "$DUMP_FILE"
  pg_restore --list "$DUMP_FILE" > /dev/null
fi

(
  cd "$OUTPUT_DIR"
  sha256sum "$DUMP_NAME" > "${DUMP_NAME}.sha256"
)

if [[ -n "$RETENTION_DAYS" ]]; then
  find "$OUTPUT_DIR" -maxdepth 1 -type f \( -name 'hhbao_*.dump' -o -name 'hhbao_*.dump.sha256' \) -mtime +"$RETENTION_DAYS" -delete
fi

echo "BACKUP_FILE=${DUMP_FILE}"
echo "CHECKSUM_FILE=${CHECKSUM_FILE}"
