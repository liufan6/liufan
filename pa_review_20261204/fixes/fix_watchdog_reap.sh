#!/usr/bin/env bash
# Fixes for gate_watchdog_v3.sh defects L1-O1/O3/O4. Patch fragments:
# 1) reap_old verifies /proc/<pid>/cmdline belongs to the collector
#    before killing (pid-reuse safety).
# 2) watchdog takes its own flock so two watchdogs cannot race starts.
# 3) crash-loop backoff: restart delay doubles up to a cap, resets on
#    a healthy interval.
set -u

COLLECTOR="collectors/gate_ws_collector_v3.py"
PIDFILE="collectors/gate_collector.pid"
WD_LOCK="/tmp/user/gate_watchdog.lock"

# --- watchdog single instance (insert after mkdir -p logs tick_data) ---
mkdir -p "$(dirname "$WD_LOCK")"
exec 9>"$WD_LOCK"
if ! flock -n 9; then
  echo "[$(date -u +%FT%TZ)] another watchdog holds $WD_LOCK; exit" >> logs/gate_watchdog.log
  exit 0
fi

# --- pid ownership check (replaces bare kill in reap_old / term) ---
pid_is_collector() {
  local pid="$1"
  [ -n "$pid" ] && [ -r "/proc/$pid/cmdline" ] || return 1
  tr '\0' ' ' < "/proc/$pid/cmdline" | grep -q "python3 ${COLLECTOR}"
}

reap_old_fixed() {
  [ -f "$PIDFILE" ] || return 0
  local oldpid
  oldpid=$(sed -n 's/^pid=\([0-9]*\).*/\1/p' "$PIDFILE")
  if pid_is_collector "$oldpid"; then
    kill "$oldpid" 2>/dev/null
    local i=0
    while kill -0 "$oldpid" 2>/dev/null && [ "$i" -lt 5 ]; do sleep 1; i=$((i+1)); done
    pid_is_collector "$oldpid" && kill -9 "$oldpid" 2>/dev/null
  fi
  rm -f "$PIDFILE"
}

# --- crash-loop backoff (wrap the main loop restart branch) ---
# BACKOFF starts at INTERVAL, doubles per consecutive failed start up to
# BACKOFF_MAX, resets to INTERVAL after one healthy check.
BACKOFF="${INTERVAL:-60}"
BACKOFF_MAX=900
note_restart() {
  sleep "$BACKOFF"
  BACKOFF=$(( BACKOFF * 2 ))
  [ "$BACKOFF" -gt "$BACKOFF_MAX" ] && BACKOFF="$BACKOFF_MAX"
}
note_healthy() { BACKOFF="${INTERVAL:-60}"; }
