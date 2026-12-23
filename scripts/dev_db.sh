#!/usr/bin/env bash
# Start or stop a private PostgreSQL cluster in ./.pgdata (needs no root, touches
# no existing database). Usage: scripts/dev_db.sh start|stop
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
data="$root/.pgdata"
port="${PGPORT_DEV:-54329}"
# Unix socket paths are limited to ~107 bytes, so the socket cannot live in a deeply
# nested project folder. Use a short directory that only this user can enter.
sock="${XDG_RUNTIME_DIR:-/tmp}/slot-hold-$(id -u)"
bin="${PG_BIN:-$(dirname "$(command -v pg_ctl || ls /usr/lib/postgresql/*/bin/pg_ctl | tail -1)")}"

case "${1:-}" in
  start)
    [ -d "$data" ] || "$bin/initdb" -D "$data" -U slot --auth=trust >/dev/null
    mkdir -p -m 700 "$sock"
    [ -O "$sock" ] || { echo "$sock is owned by another user" >&2; exit 1; }
    # Listens on a Unix socket only; nothing is exposed on the network.
    "$bin/pg_ctl" -D "$data" -l "$data/server.log" -w \
      -o "-p $port -k '$sock' -c unix_socket_permissions=0700 -c listen_addresses=''" start >/dev/null
    "$bin/createdb" -h "$sock" -p "$port" -U slot slot_hold 2>/dev/null || true
    echo "export DATABASE_URL='postgresql://slot@/slot_hold?host=$sock&port=$port'"
    ;;
  stop) "$bin/pg_ctl" -D "$data" stop ;;
  *) echo "usage: $0 start|stop" >&2; exit 2 ;;
esac
