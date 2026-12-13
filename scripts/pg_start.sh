#!/bin/sh
# Start a PostgreSQL 16.4 cluster dedicated to this ticket on TCP 127.0.0.1:55804.
# No other work order shares this data directory or port.
set -eu
cd "$(dirname "$0")/.."

BASE=${PG_BASE:-/workspace/bounty-work/.pgc2860}
PORT=${PG_PORT:-55804}
DB=${PG_DB:-qa_2860}
DB_USER=${PG_USER:-postgres}
PASS=${PG_PASSWORD:-poc_local_pw}

if [ -z "${PG_BIN:-}" ]; then
  if command -v pg_config >/dev/null 2>&1; then
    PG_BIN=$(pg_config --bindir)
    PG_LIB=$(pg_config --libdir)
  else
    PG_BIN=/workspace/bounty-work/.pg16/root/bin
    PG_LIB=/workspace/bounty-work/.pg16/root/lib
  fi
fi
export LD_LIBRARY_PATH="$PG_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

if "$PG_BIN/pg_ctl" -D "$BASE/data" status >/dev/null 2>&1; then
  echo "postgres: already running on port $PORT"
else
  mkdir -p "$BASE/sock"
  if [ ! -s "$BASE/data/PG_VERSION" ]; then
    TPL=${PG_TEMPLATE:-/workspace/bounty-work/.pgt/data}
    rm -rf "$BASE/data"
    mkdir -p "$BASE/data"
    # Only the three system databases and the WAL/transaction directories are
    # needed to boot a fresh cluster; copying a whole template tree would drag
    # along every throw-away database of earlier tickets.
    for f in PG_VERSION postgresql.conf postgresql.auto.conf pg_ident.conf; do
      cp -a "$TPL/$f" "$BASE/data/$f"
    done
    for d in base/1 base/4 base/5 global pg_wal pg_xact pg_multixact pg_subtrans \
             pg_commit_ts pg_logical pg_stat pg_stat_tmp pg_tblspc pg_twophase \
             pg_notify pg_serial pg_snapshots pg_dynshmem pg_replslot; do
      mkdir -p "$BASE/data/$(dirname "$d")"
      cp -a "$TPL/$d" "$BASE/data/$d"
    done
    chmod 700 "$BASE/data"
    # The template carries dozens of catalog rows whose data directories were
    # not copied. Prune them once, when the cluster is created — never on a
    # restart, where it would silently drop this ticket's database.
    cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
HBA
    rm -f "$BASE/data/postmaster.pid"
    "$PG_BIN/pg_ctl" -D "$BASE/data" -o "-p $PORT -k $BASE/sock -c listen_addresses=127.0.0.1 \
      -c fsync=off -c max_connections=100 -c password_encryption=scram-sha-256" \
      -l "$BASE/server.log" -w -t 60 start >/dev/null
    python3 - "$PORT" "$DB_USER" <<'PY'
import sys

import psycopg

port, user = sys.argv[1:3]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=None,
                     dbname="postgres", autocommit=True) as conn:
    conn.execute("DELETE FROM pg_database WHERE datname NOT IN ('postgres','template0','template1')")
PY
    "$PG_BIN/pg_ctl" -D "$BASE/data" -m fast stop >/dev/null
    rm -f "$BASE/data/postmaster.pid"
  fi
  rm -f "$BASE/data/postmaster.pid"
  cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
HBA
  "$PG_BIN/pg_ctl" -D "$BASE/data" -o "-p $PORT -k $BASE/sock -c listen_addresses=127.0.0.1 \
    -c fsync=off -c max_connections=100 -c password_encryption=scram-sha-256" \
    -l "$BASE/server.log" -w -t 60 start >/dev/null
fi

python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg
from psycopg import sql

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=None,
                     dbname="postgres", autocommit=True) as conn:
    conn.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(sql.Identifier(user), sql.Literal(password)))
    exists = conn.execute("select 1 from pg_database where datname = %s", (db,)).fetchone()
    if not exists:
        conn.execute(f'CREATE DATABASE "{db}"')
PY

cat > "$BASE/data/pg_hba.conf" <<'HBA'
local   all             all                                     trust
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
HBA
python3 - "$PORT" "$DB_USER" <<'PY'
import sys

import psycopg

port, user = sys.argv[1:3]
with psycopg.connect(host="127.0.0.1", port=port, user=user, dbname="postgres",
                     autocommit=True) as conn:
    conn.execute("SELECT pg_reload_conf()")
PY

export PGPASSWORD="$PASS"
python3 - "$PORT" "$DB_USER" "$PASS" "$DB" <<'PY'
import sys

import psycopg

port, user, password, db = sys.argv[1:5]
with psycopg.connect(host="127.0.0.1", port=port, user=user, password=password, dbname=db) as conn:
    print("postgres:", conn.execute("select version()").fetchone()[0])
    print("port:", port)
PY
