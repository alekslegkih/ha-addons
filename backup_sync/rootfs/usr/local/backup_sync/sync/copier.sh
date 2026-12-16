#!/command/with-contenv bashio
# shellcheck shell=bash

set -uo pipefail

RUNTIME_ENV="${RUNTIME_DIR}/runtime.env"

if [ ! -f "$RUNTIME_ENV" ]; then
    echo "runtime.env not found"
    exit 1
fi

set -a
source "$RUNTIME_ENV"
set +a

SPACE_RETRY_DELAY=30
SPACE_WARNED=0

emit() {
    python3 "${APP_DIR}/ha/emit_cli.py" "$@" || true
}

# ---------------------------------------------------------
# helpers
# ---------------------------------------------------------

now() {
    date +%s
}

human_size() {
    numfmt --to=iec --suffix=B "$1" 2>/dev/null || echo "$1"
}

queue_peek() {
    local line
    [ -s "${QUEUE_FILE}" ] || return 1

    IFS= read -r line < "${QUEUE_FILE}" || return 1

    printf '%s\n' "${line}"
}

queue_drop_first() {
    [ -s "${QUEUE_FILE}" ] || return 0

    sed -i '1d' "${QUEUE_FILE}"
}

query_backup_job() {
    local slug="$1"

    python3 - "$slug" <<'PY'
import json
import os
import sys
import urllib.request

slug = sys.argv[1]
token = os.environ.get("SUPERVISOR_TOKEN", "")
if not token:
    print("error|SUPERVISOR_TOKEN is not set")
    sys.exit(0)

request = urllib.request.Request(
    "http://supervisor/jobs/info",
    headers={"Authorization": "Bearer " + token},
)

try:
    with urllib.request.urlopen(request, timeout=5) as response:
        data = json.load(response)
except Exception as exc:
    detail = str(exc).replace("\n", " ")
    print("error|" + detail)
    sys.exit(0)

backup_jobs = ("backup_manager_full_backup", "backup_manager_partial_backup")


def walk(jobs):
    for job in jobs:
        if not isinstance(job, dict):
            continue
        yield job
        yield from walk(job.get("child_jobs") or [])


match = None
for job in walk(data.get("jobs") or []):
    if job.get("name") in backup_jobs and job.get("reference") == slug:
        match = job
        break

if match is None:
    print("notfound|")
elif not match.get("done"):
    print("pending|")
elif match.get("errors"):
    errors = match.get("errors") or []
    message = ""
    if errors and isinstance(errors[0], dict):
        message = str(errors[0].get("message", ""))
    print("failed|" + message.replace("\n", " "))
else:
    print("success|")
PY
}

wait_stable() {
    local name="$1"
    local src="$2"
    local slug
    local line status detail
    local interval=10
    local max_wait=1800
    local started now_elapsed
    local last_api_error="__none__"
    local last_size=""
    local last_mtime=""
    local stable_checks=0

    slug="${name%.tar.gz}"
    slug="${slug%.tar}"
    started=$(now)

    while true; do
        # A queued file can outlive its Supervisor job (for example after an
        # addon restart). Never poll /jobs/info forever in that situation.
        if [ ! -f "${src}" ]; then
            bashio::log.yellow "  ⏭ Backup file no longer exists: ${name}"
            return 1
        fi

        line="$(query_backup_job "${slug}")"
        if [ -z "${line}" ]; then
            status="error"
            detail="empty response from job query"
        else
            status="${line%%|*}"
            detail="${line#*|}"
        fi

        case "${status}" in
            success)
                return 0
                ;;
            failed)
                bashio::log.red "  ✗ Backup job for ${name} finished with errors: ${detail}"
                return 1
                ;;
            pending)
                # A known active job is authoritative; wait for Supervisor.
                stable_checks=0
                last_size=""
                last_mtime=""
                ;;
            notfound|error|*)
                if [ "${detail}" != "${last_api_error}" ]; then
                    bashio::log.yellow "  ! Backup job is not available from Supervisor (${status}: ${detail}); checking file stability"
                    last_api_error="${detail}"
                fi

                # Fallback for stale queue entries / jobs no longer exposed by
                # Supervisor: require size and mtime to remain unchanged for
                # six consecutive checks (60 seconds) before copying.
                current_size=$(stat -c %s "${src}" 2>/dev/null || echo "")
                current_mtime=$(stat -c %Y "${src}" 2>/dev/null || echo "")
                if [ -n "${current_size}" ] && [ -n "${current_mtime}" ] &&
                   [ "${current_size}" = "${last_size}" ] &&
                   [ "${current_mtime}" = "${last_mtime}" ]; then
                    stable_checks=$((stable_checks + 1))
                else
                    stable_checks=0
                fi
                last_size="${current_size}"
                last_mtime="${current_mtime}"

                if [ "${stable_checks}" -ge 6 ]; then
                    bashio::log.yellow "  ! Supervisor job not found; file remained unchanged for 60 seconds, proceeding with copy"
                    return 0
                fi
                ;;
        esac

        now_elapsed=$(($(now) - started))
        if [ "${now_elapsed}" -ge "${max_wait}" ]; then
            bashio::log.red "  ✗ Timed out waiting for backup job: ${name} (${max_wait}s)"
            return 1
        fi

        sleep "${interval}"
    done
}
cleanup_old() {
    [ "${MAX_COPIES}" -le 0 ] && return 0

    local count
    count=$(ls -1t "${TARGET_PATH}"/*.tar* 2>/dev/null | wc -l || echo 0)

    while [ "${count}" -gt "${MAX_COPIES}" ]; do
        old=$(ls -1t "${TARGET_PATH}"/*.tar* | tail -n 1)
        bashio::log.yellow " • Removing old backup: $(basename "$old")"
        rm -f "$old"
        emit copy_service "{\"reason\":\"backup_deleted\",\"filename\":\"$(basename "$old")\"}"
        count=$((count - 1))
    done
}

check_free_space() {
    local size="$1"
    local path="$2"
    local suppress="${3:-0}"

    local free
    free=$(df -B1 "$path" | awk 'NR==2 {print $4}')

    if [ "$free" -lt "$size" ]; then
        bashio::log.red "  ✗ Not enough space: $(human_size "$free") free, need $(human_size "$size")"

        if [ "${suppress}" -eq 0 ]; then
            emit storage_failed "{\"reason\":\"device_error\",\"error\":\"no_space\",\"available\":${free},\"required\":${size}}"
        fi

        return 1
    fi

    return 0
}

copy_one() {

    local src="$1"
    local name tmp size size_mb
    local wait_start wait_end wait_sec
    local copy_start copy_end copy_sec speed
    local COPY_TIMEOUT mount_path

    name="$(basename "$src")"
    tmp="${TARGET_PATH}/.${name}.tmp"

    bashio::log "New backup detected:  $(date '+%Y-%m-%d %H:%M:%S')"
    bashio::log "Backup file: ${name}"

    # -------------------------
    # backup job completion
    # -------------------------

    bashio::log "  • Waiting for backup job to finish..."

    wait_start=$(now)
    if ! wait_stable "$name" "$src"; then
        wait_end=$(now)
        wait_sec=$((wait_end - wait_start))
        bashio::log.red "  ✗ Backup job did not finish successfully (${wait_sec}s) — skipping copy"
        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi
    wait_end=$(now)

    wait_sec=$((wait_end - wait_start))

    size=$(stat -c %s "$src" 2>/dev/null || echo 0)
    size_mb=$((size / 1048576))

    if ! check_free_space "$size" "$TARGET_PATH" "${SPACE_WARNED}"; then
        SPACE_WARNED=1
        bashio::log.yellow "  ⏭ Skipping copy due to insufficient space (will retry)"
        return 2
    fi

    SPACE_WARNED=0

    bashio::log "  • Backup job finished (${wait_sec}s)"
    emit copy_service "{\"reason\":\"copy_started\",\"filename\":\"${name}\",\"size_bytes\":${size}}"

    # -------------------------
    # copy phase
    # -------------------------

    bashio::log "  • Copying..."

    COPY_TIMEOUT=$(( size_mb + 120 ))

    copy_start=$(now)

    if ! timeout --kill-after=10 "${COPY_TIMEOUT}" cp "$src" "$tmp"; then

    bashio::log.red "  ✗ Copy failed or stalled"
    rm -f "$tmp"

        mount_path="$(dirname "${TARGET_PATH}")"

        if ! mountpoint -q "${mount_path}"; then
            bashio::log.red "  ✗ Target storage not mounted (${mount_path})"
            emit storage_failed "{\"reason\":\"device_error\",\"error\":\"Target device disconnected\"}"
            exit 1
        fi

        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi

    if ! mv "$tmp" "${TARGET_PATH}/${name}"; then
        bashio::log.red "  ✗ Failed to finalize backup: unable to move temporary file into place"
        rm -f "$tmp"
        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi

    copy_end=$(now)
    copy_sec=$((copy_end - copy_start))
    [ "$copy_sec" -le 0 ] && copy_sec=1

    speed=$((size / copy_sec))

    bashio::log.green "  ✓ Done ($(human_size "$size")) in ${copy_sec}s ($(human_size "$speed")/s)"
    emit copy_service "{\"reason\":\"copy_completed\",\"filename\":\"${name}\",\"size_bytes\":${size},\"seconds\":${copy_sec},\"speed_bps\":${speed}}"

    cleanup_old

    return 0
}

# ---------------------------------------------------------
# main loop
# ---------------------------------------------------------

while true; do
    file=$(queue_peek || true)

    if [ -z "${file:-}" ]; then
        if [ -s "${QUEUE_FILE}" ]; then
            queue_drop_first
            continue
        fi

        sleep 5
        continue
    fi

    copy_one "$file"
    rc=$?

    case "${rc}" in
        0)
            queue_drop_first
            ;;
        2)
            bashio::log.yellow "  ⏸ Insufficient free space — retrying in ${SPACE_RETRY_DELAY}s"
            sleep "${SPACE_RETRY_DELAY}"
            ;;
        *)
            queue_drop_first
            ;;
    esac
done
