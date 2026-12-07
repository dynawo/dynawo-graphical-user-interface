#!/usr/bin/env bash
#
# Copyright (c) 2026, RTE (http://www.rte-france.com)
# See AUTHORS.txt
# All rights reserved.
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, you can obtain one at http://mozilla.org/MPL/2.0/.
# SPDX-License-Identifier: MPL-2.0
#
# run.sh — start the Dynawo GUI for local development on Linux/macOS.
#
# Launches the FastAPI backend (uvicorn, port 8000) and the React/Vite dev
# server (port 5173) together, and shuts both down cleanly on Ctrl+C. The Vite
# dev server proxies /api/* to the backend, so open the app at :5173.
# A port already taken by another program is skipped for the next free one;
# BACKEND_PORT and FRONTEND_PORT set where the search starts.
#
# Run ./install.sh first. Environment variables from the README (SESSION_TTL,
# MAX_CONCURRENT_SIMS, DYNAWO_DEFAULT_EXE, ...) are passed through to the
# backend, e.g.:
#   SESSION_TTL=7200 ./run.sh
#
# Usage:
#   ./run.sh
#   ./run.sh --test [pytest options]   run the unit tests (backend, then frontend)
#                                      instead of the app. Options go to pytest,
#                                      e.g. ./run.sh --test -k par -v
#
# --test installs the test dependencies (requirements-dev.txt) into .venv on
# first use, and again whenever that file changes.

set -euo pipefail

# Resolve the repo root from the script location so this works from any CWD.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

VENV_DIR="$ROOT/.venv"
FRONTEND_DIR="$ROOT/frontend"
BACKEND_PORT="${BACKEND_PORT:-8000}"
FRONTEND_PORT="${FRONTEND_PORT:-5173}"

info()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn()  { printf '\033[1;33m ⚠\033[0m %s\n' "$*" >&2; }
fail()  { printf '\033[1;31m ✗\033[0m %s\n' "$*" >&2; exit 1; }

if [ "${1:-}" = "-h" ] || [ "${1:-}" = "--help" ]; then
    # Print the leading doc-comment block (skip shebang, stop at code).
    awk 'NR==1{next} /^#/{sub(/^# ?/,""); print; next} {exit}' "${BASH_SOURCE[0]}"
    exit 0
fi

# --- tests -------------------------------------------------------------------
# Handled before the guards below: the tests need .venv, not the frontend's
# node_modules, nor the servers.

if [ "${1:-}" = "--test" ]; then
    shift
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        fail "Backend not installed (no .venv). Run ./install.sh first."
    fi
    # Reinstalled whenever requirements-dev.txt changes: its checksum at the
    # last successful install is kept in .venv, so adding a test dependency
    # needs no manual step. (cksum, being POSIX, works on Linux and macOS.)
    DEV_STAMP="$VENV_DIR/.requirements-dev.cksum"
    DEV_SUM="$(cksum < "$ROOT/requirements-dev.txt")"
    if [ "$(cat "$DEV_STAMP" 2>/dev/null)" != "$DEV_SUM" ]; then
        info "Installing test dependencies (requirements-dev.txt)"
        "$VENV_DIR/bin/python" -m pip install -r "$ROOT/requirements-dev.txt"
        printf '%s\n' "$DEV_SUM" > "$DEV_STAMP"
    fi
    # Vitest is a devDependency: missing from a node_modules installed before
    # it was added, so installed here rather than failing with "not found".
    if [ ! -x "$FRONTEND_DIR/node_modules/.bin/vitest" ]; then
        info "Installing frontend dependencies (npm install)"
        # npm install, NOT npm ci — see install.sh.
        ( cd "$FRONTEND_DIR" && npm install )
    fi

    # Both suites always run, so one failing does not hide the other's result.
    STATUS=0
    info "Running backend unit tests"
    "$VENV_DIR/bin/python" -m pytest "$@" || STATUS=1
    info "Running frontend unit tests"
    ( cd "$FRONTEND_DIR" && npm test ) || STATUS=1
    if [ "$STATUS" -eq 0 ]; then
        info "All tests passed"
    else
        warn "Some tests failed — see above"
    fi
    exit "$STATUS"
fi

# --- guards ------------------------------------------------------------------

if [ ! -x "$VENV_DIR/bin/uvicorn" ]; then
    fail "Backend not installed (no .venv). Run ./install.sh first."
fi
if [ ! -d "$FRONTEND_DIR/node_modules" ]; then
    fail "Frontend not installed (no frontend/node_modules). Run ./install.sh first."
fi

# --- ports -------------------------------------------------------------------

# Whether something already listens on a local port (bash's /dev/tcp, no extra tool).
port_busy() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

# The first free port from $1, among the next 20.
free_port() {
    local port
    for ((port = $1; port < $1 + 20; port++)); do
        if ! port_busy "$port"; then
            echo "$port"
            return 0
        fi
    done
    return 1
}

WANTED_BACKEND_PORT="$BACKEND_PORT"
WANTED_FRONTEND_PORT="$FRONTEND_PORT"
BACKEND_PORT="$(free_port "$BACKEND_PORT")" \
    || fail "Ports ${WANTED_BACKEND_PORT}-$((WANTED_BACKEND_PORT + 19)) are all taken: free one, or set BACKEND_PORT."
FRONTEND_PORT="$(free_port "$FRONTEND_PORT")" \
    || fail "Ports ${WANTED_FRONTEND_PORT}-$((WANTED_FRONTEND_PORT + 19)) are all taken: free one, or set FRONTEND_PORT."
[ "$BACKEND_PORT" = "$WANTED_BACKEND_PORT" ] \
    || warn "Port ${WANTED_BACKEND_PORT} is taken by another program: the backend uses ${BACKEND_PORT}."
[ "$FRONTEND_PORT" = "$WANTED_FRONTEND_PORT" ] \
    || warn "Port ${WANTED_FRONTEND_PORT} is taken by another program: the frontend uses ${FRONTEND_PORT}."
# Read by frontend/vite.config.ts to proxy /api to the backend.
export BACKEND_PORT

# --- process management ------------------------------------------------------

PIDS=()

cleanup() {
    # Avoid re-entrancy while we tear down.
    trap - INT TERM EXIT
    info "Shutting down..."
    for pid in "${PIDS[@]}"; do
        # Kill the whole process group so uvicorn's --reload workers and
        # vite's child processes go down too.
        kill -TERM "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    done
    wait 2>/dev/null || true
}
# Stopped by Ctrl+C: clean up, then stop here rather than go on waiting.
trap 'cleanup; exit 130' INT TERM
trap cleanup EXIT

# --- launch ------------------------------------------------------------------

info "Starting backend  → http://localhost:${BACKEND_PORT}  (Swagger at /docs)"
# setsid gives the backend its own process group so cleanup can kill reload
# workers as a group; fall back to a plain launch if setsid is unavailable.
if command -v setsid >/dev/null 2>&1; then
    setsid "$VENV_DIR/bin/uvicorn" api.main:app --reload --port "$BACKEND_PORT" &
else
    "$VENV_DIR/bin/uvicorn" api.main:app --reload --port "$BACKEND_PORT" &
fi
BACKEND_PID=$!
PIDS+=("$BACKEND_PID")

info "Starting frontend → http://localhost:${FRONTEND_PORT}  (open this one)"
if command -v setsid >/dev/null 2>&1; then
    ( cd "$FRONTEND_DIR" && exec setsid npm run dev -- --port "$FRONTEND_PORT" --strictPort ) &
else
    ( cd "$FRONTEND_DIR" && exec npm run dev -- --port "$FRONTEND_PORT" --strictPort ) &
fi
PIDS+=($!)

# --- announce when ready -----------------------------------------------------
# Wait until the GUI's backend answers its health check (another program on the
# port would not) and the frontend accepts connections, then print a clear
# "open this" banner. Without this the URL scrolls off screen behind uvicorn
# and Vite startup logs. Gives up after ~60s in case startup fails.
backend_ready() {
    "$VENV_DIR/bin/python" - "$BACKEND_PORT" 2>/dev/null <<'PY'
import json, sys, urllib.request
# Straight to the local server, whatever proxy the environment sets.
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(f"http://127.0.0.1:{sys.argv[1]}/api/health", timeout=2) as answer:
        sys.exit(0 if json.load(answer).get("status") == "ok" else 1)
except Exception:
    sys.exit(1)
PY
}

echo
info "Servers starting — waiting for them to come up..."
READY=0
for ((i = 0; i < 60; i++)); do
    if ! kill -0 "$BACKEND_PID" 2>/dev/null; then
        fail "The backend stopped while starting — see its messages above."
    fi
    if backend_ready && port_busy "$FRONTEND_PORT"; then
        READY=1
        break
    fi
    sleep 1
done

echo
if [ "$READY" -eq 1 ]; then
    printf '\033[1;32m════════════════════════════════════════════════════════\033[0m\n'
    printf '\033[1;32m  ✓  Dynawo GUI is ready\033[0m\n\n'
    printf '     Open  \033[1;36mhttp://localhost:%s\033[0m  in your browser\n\n' "${FRONTEND_PORT}"
    printf '     Swagger API docs:  http://localhost:%s/docs\n' "${BACKEND_PORT}"
    printf '     Press Ctrl+C here to stop both servers\n'
    printf '\033[1;32m════════════════════════════════════════════════════════\033[0m\n'
else
    warn "The servers did not answer within 60s (backend on port ${BACKEND_PORT}, frontend on ${FRONTEND_PORT}) — check the logs above."
    warn "If they are still starting, open http://localhost:${FRONTEND_PORT} in your browser manually."
fi
echo

# Wait for any child to exit; if one dies, cleanup() (via EXIT trap) stops the other.
wait -n 2>/dev/null || wait
