#!/bin/bash
# SPDX-License-Identifier: Apache-2.0
# Partition, account, QoS, time, CPU and memory are supplied by the caller's
# server profile as sbatch flags; this script has no site defaults. Omitted flags
# fall back to the cluster's own partition defaults.
#SBATCH --signal=B:SIGTERM@30

# Remote coperceive serve session on Slurm compute node
# Runs coperceive serve bound to the node's cluster IP with token authentication.

set -euo pipefail

UUID="${COPERCEIVE_REMOTE_UUID:-$(python3 -c 'import uuid; print(uuid.uuid4())')}"
DATA_ROOT="${COPERCEIVE_REMOTE_ROOT:-}"
TOKEN_FILE="${COPERCEIVE_REMOTE_TOKEN_FILE:-}"

if [ -z "${DATA_ROOT}" ]; then
    echo "Error: COPERCEIVE_REMOTE_ROOT is required" >&2
    exit 1
fi

if [ -z "${TOKEN_FILE}" ] || [ ! -f "${TOKEN_FILE}" ]; then
    echo "Error: Valid COPERCEIVE_REMOTE_TOKEN_FILE is required" >&2
    exit 1
fi

# The session id names files under ~/.coperceive and the Slurm job, so it is a
# plain file name: letters, digits, '.', '_' and '-', at most 128 characters
# (the rule `coperceive remote start` applies before it submits).
case "${UUID}" in
    '' | *[!0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ._-]*)
        echo "Error: the session id may only use letters, digits, '.', '_' and '-'" >&2
        exit 1
        ;;
esac
if [ "${#UUID}" -gt 128 ]; then
    echo "Error: the session id is longer than 128 characters" >&2
    exit 1
fi

# Paths reach the server's argv, the newline-separated media list and the
# session file. A control character (newline, carriage return, escape, ...) in
# one is never a real folder name; refuse it rather than pass it on.
has_control_char() {
    case "$1" in
        *[[:cntrl:]]*) return 0 ;;
    esac
    return 1
}
for checked in DATA_ROOT TOKEN_FILE COPERCEIVE_REMOTE_PYTHON COPERCEIVE_REMOTE_STATIC \
    COPERCEIVE_EXTRA_ARGS; do
    if has_control_char "${!checked:-}"; then
        echo "Error: ${checked} contains a control character" >&2
        exit 1
    fi
done
# The media list is newline-separated: check each root on its own. (Checked here,
# before the EXIT trap below, whose cleanup would turn this exit into success.)
if [ -n "${COPERCEIVE_REMOTE_MEDIA_ROOTS:-}" ]; then
    while IFS= read -r media; do
        if has_control_char "${media}"; then
            echo "Error: a media root in COPERCEIVE_REMOTE_MEDIA_ROOTS contains a control character" >&2
            exit 1
        fi
    done <<< "${COPERCEIVE_REMOTE_MEDIA_ROOTS}"
fi

SESSIONS_DIR="${HOME}/.coperceive/sessions"
LOGS_DIR="${HOME}/.coperceive/logs"
mkdir -p -m 0700 "${SESSIONS_DIR}" "${LOGS_DIR}"

SESSION_FILE="${SESSIONS_DIR}/${UUID}.json"

# Resolve compute node cluster IP (first non-loopback IP)
NODE_IP=$(hostname -I | awk '{print $1}')
if [ -z "${NODE_IP}" ]; then
    NODE_IP="127.0.0.1"
fi

# The server picks its own port: started with --port 0 --port-file it binds a
# free port, writes the one line "port=<n>" to this file (a complete file,
# renamed into place) and serves on that same socket, so no other process can
# take the port between choosing it and listening on it (ADR 0023). The file
# sits beside the session file: the folder is this user's (0700) and the
# session id is a plain file name (checked above).
PORT_FILE="${SESSIONS_DIR}/${UUID}.port"
rm -f -- "${PORT_FILE}"

# Prints the port from the server's report. Status 1: no report yet. Status 2:
# a report that is not exactly "port=<1..65535>".
read_port_report() {
    local line=""
    [ -f "$1" ] || return 1
    IFS= read -r line < "$1" || true
    case "${line}" in
        port=[1-9]*) line="${line#port=}" ;;
        *) return 2 ;;
    esac
    case "${line}" in
        *[!0123456789]*) return 2 ;;
    esac
    if [ "${#line}" -gt 5 ] || [ "${line}" -gt 65535 ]; then
        return 2
    fi
    printf '%s\n' "${line}"
}

# Resolve Python interpreter: the server profile's chosen interpreter first,
# then whatever python3 the compute node provides. Never install anything here.
if [ -n "${COPERCEIVE_REMOTE_PYTHON:-}" ] && [ -x "${COPERCEIVE_REMOTE_PYTHON}" ]; then
    PYTHON_BIN="${COPERCEIVE_REMOTE_PYTHON}"
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
else
    echo "Error: no Python 3 interpreter was found on this compute node. Set the interpreter in the server profile, or ask your cluster administrators." >&2
    exit 1
fi

if [ -n "${COPERCEIVE_REPO_ROOT:-}" ] && [ -d "${COPERCEIVE_REPO_ROOT}/coperceive" ]; then
    export PYTHONPATH="${COPERCEIVE_REPO_ROOT}:${PYTHONPATH:-}"
fi

echo "Starting coperceive remote serve on ${NODE_IP} (job ${SLURM_JOB_ID:-none}, uuid ${UUID})..."

# Heartbeat lease configuration (default: 600s / 10 min, 0 to disable)
HEARTBEAT_TIMEOUT="${COPERCEIVE_HEARTBEAT_TIMEOUT:-600}"
HEARTBEAT_FILE="${SESSIONS_DIR}/${UUID}.heartbeat"
touch "${HEARTBEAT_FILE}"
chmod 0600 "${HEARTBEAT_FILE}"
# The served viewer renews the lease while it answers requests (serve
# --heartbeat-file); idle, nothing renews it and the watchdog below ends the job.
HEARTBEAT_ARGS=()
if [ "${HEARTBEAT_TIMEOUT}" -gt 0 ] 2>/dev/null; then
    HEARTBEAT_ARGS=(--heartbeat-file "${HEARTBEAT_FILE}")
fi

cleanup() {
    trap - SIGTERM SIGINT EXIT
    echo "Caught signal, stopping remote coperceive serve (PID ${SERVE_PID:-none})..."
    if [ -n "${WATCHDOG_PID:-}" ] && kill -0 "${WATCHDOG_PID}" 2>/dev/null; then
        kill "${WATCHDOG_PID}" 2>/dev/null || true
    fi
    if [ -n "${SERVE_PID:-}" ] && kill -0 "${SERVE_PID}" 2>/dev/null; then
        kill -TERM "${SERVE_PID}" 2>/dev/null || true
        for _ in {1..25}; do
            if ! kill -0 "${SERVE_PID}" 2>/dev/null; then
                break
            fi
            sleep 0.2
        done
        kill -KILL "${SERVE_PID}" 2>/dev/null || true
    fi
    if [ -f "${SESSION_FILE}" ]; then
        rm -f "${SESSION_FILE}"
    fi
    if [ -f "${TOKEN_FILE}" ]; then
        rm -f "${TOKEN_FILE}"
    fi
    if [ -f "${HEARTBEAT_FILE}" ]; then
        rm -f "${HEARTBEAT_FILE}"
    fi
    rm -f -- "${PORT_FILE}"
    echo "Remote session cleaned up."
    # 0, except when the server never reported its port (below).
    exit "${JOB_STATUS:-0}"
}
trap cleanup SIGTERM SIGINT EXIT

# The desktop app uploads its built viewer bundle to a per-version cache dir
# under the login home (shared with compute nodes on this cluster) and passes it
# as COPERCEIVE_REMOTE_STATIC; serve it so Remote mode has a page without Node
# or a build on the login node.
STATIC_ARGS=()
if [ -n "${COPERCEIVE_REMOTE_STATIC:-}" ]; then
    if [ ! -f "${COPERCEIVE_REMOTE_STATIC}/index.html" ]; then
        echo "Remote viewer page missing at ${COPERCEIVE_REMOTE_STATIC}" >&2
        exit 1
    fi
    STATIC_ARGS=(--static "${COPERCEIVE_REMOTE_STATIC}")
fi

# Camera images of a cluster dataset are read from its raw root: one allow-listed
# directory per line, each passed as its own argument.
MEDIA_ARGS=()
if [ -n "${COPERCEIVE_REMOTE_MEDIA_ROOTS:-}" ]; then
    while IFS= read -r media; do
        [ -n "${media}" ] && MEDIA_ARGS+=(--media-root "${media}")
    done <<< "${COPERCEIVE_REMOTE_MEDIA_ROOTS}"
fi

# Launch server binding to cluster IP with token-file
# Note: Token is in a 0600 file and NEVER on argv
"${PYTHON_BIN}" -m coperceive serve \
    --host "${NODE_IP}" \
    --port 0 \
    --port-file "${PORT_FILE}" \
    --token-file "${TOKEN_FILE}" \
    --root "${DATA_ROOT}" \
    ${STATIC_ARGS[@]+"${STATIC_ARGS[@]}"} \
    ${MEDIA_ARGS[@]+"${MEDIA_ARGS[@]}"} \
    ${HEARTBEAT_ARGS[@]+"${HEARTBEAT_ARGS[@]}"} \
    ${COPERCEIVE_EXTRA_ARGS:-} &
SERVE_PID=$!

# Wait for the server's port report: 300 checks 0.2 s apart, 60 s, the time the
# desktop app gives its own local server to report and answer (ADR 0023). The
# session file below is written only once the port is known, so a reader never
# sees a port the server does not hold.
PORT=""
for _ in {1..300}; do
    REPORT_STATUS=0
    PORT="$(read_port_report "${PORT_FILE}")" || REPORT_STATUS=$?
    if [ "${REPORT_STATUS}" -eq 0 ]; then
        break
    fi
    PORT=""
    if [ "${REPORT_STATUS}" -eq 2 ]; then
        echo "Error: coperceive serve wrote an unreadable port report to ${PORT_FILE}" >&2
        JOB_STATUS=1
        exit 1
    fi
    if ! kill -0 "${SERVE_PID}" 2>/dev/null; then
        echo "Error: coperceive serve exited before it reported its port in ${PORT_FILE}" >&2
        JOB_STATUS=1
        exit 1
    fi
    sleep 0.2
done
if [ -z "${PORT}" ]; then
    echo "Error: coperceive serve did not report its port in ${PORT_FILE} within 60 seconds" >&2
    JOB_STATUS=1
    exit 1
fi
echo "coperceive remote serve listens on ${NODE_IP}:${PORT}"

# Write the 0600 session file. The login node sends the session's bearer token
# to the "ip" and "port" read from it, so no value may be read as syntax: each
# is passed to Python as its own argument and written with json.dump (the
# program below is a quoted heredoc, nothing in it is expanded). A folder name
# such as `x", "ip": "...` stays one string in "data_root". The file is created
# 0600 beside its final name and renamed into place, so it is never half written.
NOW_TS=$(date +%s)
NODE_NAME="${SLURMD_NODENAME:-$(hostname)}"
"${PYTHON_BIN}" -I - "${SESSION_FILE}" "${UUID}" "${SLURM_JOB_ID:-0}" "${NODE_NAME}" \
    "${NODE_IP}" "${PORT}" "${SERVE_PID}" "${NOW_TS}" "${DATA_ROOT}" "${TOKEN_FILE}" <<'PY'
import json
import os
import sys
import tempfile

path, uuid, job_id, node, ip, port, pid, now, data_root, token_file = sys.argv[1:]
session = {
    "uuid": uuid,
    "job_id": int(job_id),
    "node": node,
    "ip": ip,
    "port": int(port),
    "pid": int(pid),
    "started_at": int(now),
    "last_heartbeat": int(now),
    "data_root": data_root,
    "token_file": token_file,
}
fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix=".session-", suffix=".tmp")
try:
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(session, out, indent=2)
        out.write("\n")
    os.replace(tmp, path)
finally:
    if os.path.exists(tmp):
        os.unlink(tmp)
PY

echo "Session file created: ${SESSION_FILE} (mode 0600)"

# Background watchdog for heartbeat lease timeout
if [ "${HEARTBEAT_TIMEOUT}" -gt 0 ] 2>/dev/null; then
    (
        while true; do
            sleep 5
            if [ -f "${HEARTBEAT_FILE}" ]; then
                LAST_HB=$(stat -c %Y "${HEARTBEAT_FILE}" 2>/dev/null || stat -f %m "${HEARTBEAT_FILE}" 2>/dev/null || date +%s)
                NOW=$(date +%s)
                AGE=$((NOW - LAST_HB))
                if [ "${AGE}" -ge "${HEARTBEAT_TIMEOUT}" ]; then
                    echo "Heartbeat lease expired (${AGE}s >= ${HEARTBEAT_TIMEOUT}s), stopping serve..."
                    cleanup
                    exit 0
                fi
            else
                echo "Heartbeat file removed, stopping serve..."
                cleanup
                exit 0
            fi
        done
    ) &
    WATCHDOG_PID=$!
fi

# Wait for server process
wait "${SERVE_PID}"
