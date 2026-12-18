#!/bin/sh
# Starts everything the app needs inside one container.
set -e

# Writable scratch space. Some hosts only allow writes under /tmp.
STATE=${STATE_DIR:-/tmp/drawing-analyzer}
export DATA_DIR=${DATA_DIR:-$STATE/data}
export LLM_CACHE_DIR=${LLM_CACHE_DIR:-$DATA_DIR/llm_cache}
mkdir -p "$DATA_DIR"

PGBIN=/usr/lib/postgresql/16/bin
as_postgres() {
  if [ "$(id -u)" = "0" ]; then su postgres -s /bin/sh -c "$*"; else sh -c "$*"; fi
}

if [ -z "$DATABASE_URL" ]; then
  # No hosted database configured: run a private Postgres in the container.
  PGHOME=$STATE/postgres
  PGDATA=$PGHOME/data
  mkdir -p "$PGDATA"
  if [ "$(id -u)" = "0" ]; then chown -R postgres "$PGHOME"; fi
  chmod 700 "$PGDATA"
  if [ ! -f "$PGDATA/PG_VERSION" ]; then
    as_postgres "$PGBIN/initdb -D $PGDATA -U drawings --auth=trust >/dev/null"
  fi
  as_postgres "$PGBIN/pg_ctl -D $PGDATA -l $PGHOME/pg.log -o '-c listen_addresses=127.0.0.1 -k /tmp' -w start"
  as_postgres "$PGBIN/psql -h 127.0.0.1 -U drawings -d postgres -tc \"SELECT 1 FROM pg_database WHERE datname='drawings'\" | grep -q 1 \
    || $PGBIN/createdb -h 127.0.0.1 -U drawings drawings"
  export DATABASE_URL=postgresql+psycopg://drawings@127.0.0.1:5432/drawings
fi

cd /app
python -c "from app.db import init_db; init_db()"
uvicorn app.main:app --host 127.0.0.1 --port 8000 &
python -m app.worker &

cd /web
export HOSTNAME=0.0.0.0
exec node server.js
