#!/bin/sh
# Stop the Batch B cluster and prove no postmaster survives.
set -eu
cd "$(dirname "$0")/.."
BASE=${PG_BASE:-/workspace/bounty-work/.pgc2860}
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
"$PG_BIN/pg_ctl" -D "$BASE/data" -m fast stop >/dev/null 2>&1 || true
if [ -f "$BASE/data/postmaster.pid" ]; then
  echo "postgres: postmaster.pid still present" >&2
  exit 1
fi
echo "postgres: stopped"
