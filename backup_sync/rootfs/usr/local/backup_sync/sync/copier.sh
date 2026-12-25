#!/command/with-contenv bashio
# shellcheck shell=bash

# Назначение: основной рабочий процесс копирования резервных архивов из очереди на целевое хранилище.
# Скрипт объединяет первичное сканирование и события watcher через общий формат очереди.

# Включаем строгую обработку unset-переменных и ошибок в конвейерах; автоматический exit при любой ошибке не включается.
set -uo pipefail

# Путь к runtime.env, в котором находятся пути каталогов, очередь и лимиты хранения.
RUNTIME_ENV="${RUNTIME_DIR}/runtime.env"

# Без runtime.env невозможно получить рабочую конфигурацию — завершаем процесс с ненулевым кодом.
if [ ! -f "$RUNTIME_ENV" ]; then
    echo "runtime.env not found"
    exit 1
fi

# Экспортируем все переменные, загруженные из runtime.env, чтобы их видели дочерние процессы, включая Python.
set -a
source "$RUNTIME_ENV"
set +a

# При нехватке места повторяем попытку через 30 секунд; SPACE_WARNED подавляет повторные одинаковые уведомления.
SPACE_RETRY_DELAY=30
SPACE_WARNED=0

# Унифицированная отправка событий в Home Assistant через CLI-обёртку; ошибка отправки не останавливает копирование.
emit() {
    python3 "${APP_DIR}/ha/emit_cli.py" "$@" || true
}

# ---------------------------------------------------------
# helpers
# ---------------------------------------------------------

# Возвращает текущее Unix-время в секундах; используется для расчёта длительности ожидания и копирования.
now() {
    date +%s
}

# Преобразует байты в удобный IEC-формат (KiB/MiB и т. п.); при недоступности numfmt выводит исходное число.
human_size() {
    numfmt --to=iec --suffix=B "$1" 2>/dev/null || echo "$1"
}

# Читает первую строку очереди, не удаляя её. Код 1 означает пустую очередь или невозможность чтения.
queue_peek() {
    local line
    [ -s "${QUEUE_FILE}" ] || return 1

    IFS= read -r line < "${QUEUE_FILE}" || return 1

    printf '%s\n' "${line}"
}

# Удаляет первую строку очереди после обработки элемента или окончательного отказа от него.
queue_drop_first() {
    [ -s "${QUEUE_FILE}" ] || return 0

    sed -i '1d' "${QUEUE_FILE}"
}

# Запрашивает состояние задания Supervisor по reference/slug архива.
# Результат печатается одной строкой: status|detail, чтобы Bash мог разобрать ответ.
query_backup_job() {
    local slug="$1"

# Встроенный Python используется для HTTP-запроса и обхода вложенных заданий Supervisor.
    python3 - "$slug" <<'PY'
import json
import os
import sys
import urllib.request

# slug — идентификатор задания, полученный из имени архива без .tar.gz/.tar.
slug = sys.argv[1]
# Supervisor token передаётся в заголовке Bearer; без него проверить задание нельзя.
token = os.environ.get("SUPERVISOR_TOKEN", "")
if not token:
    print("error|SUPERVISOR_TOKEN is not set")
    sys.exit(0)

# Формируем запрос к локальному Supervisor API с авторизацией.
request = urllib.request.Request(
    "http://supervisor/jobs/info",
    headers={"Authorization": "Bearer " + token},
)

# Выполняем запрос с таймаутом 5 секунд и разбираем JSON-ответ.
try:
    with urllib.request.urlopen(request, timeout=5) as response:
        data = json.load(response)
# Любая ошибка сети/HTTP/JSON преобразуется в статус error; вызывающий Bash повторит проверку.
except Exception as exc:
    detail = str(exc).replace("\n", " ")
    print("error|" + detail)
    sys.exit(0)

# Имена двух типов заданий резервного копирования, которые считаются релевантными.
backup_jobs = ("backup_manager_full_backup", "backup_manager_partial_backup")


# Рекурсивный обход дерева jobs и child_jobs: задания Supervisor могут быть вложенными.
def walk(jobs):
    for job in jobs:
# Пропускаем элементы неожиданного типа, поскольку далее обращаемся к полям словаря.
        if not isinstance(job, dict):
            continue
# Возвращаем текущее задание вызывающему циклу.
        yield job
# Затем рекурсивно обходим дочерние задания, если они присутствуют.
        yield from walk(job.get("child_jobs") or [])


# Ищем задание нужного типа с reference, совпадающим с slug текущего архива.
match = None
for job in walk(data.get("jobs") or []):
    if job.get("name") in backup_jobs and job.get("reference") == slug:
        match = job
        break

# Переводим найденное задание в компактный протокол статусов для Bash.
if match is None:
    print("notfound|")
# done отсутствует или false — задание ещё выполняется.
elif not match.get("done"):
    print("pending|")
# Наличие errors после завершения трактуется как неуспешное резервное копирование.
elif match.get("errors"):
    errors = match.get("errors") or []
    message = ""
# Если первая ошибка представлена словарём, извлекаем её message для журнала.
    if errors and isinstance(errors[0], dict):
        message = str(errors[0].get("message", ""))
    print("failed|" + message.replace("\n", " "))
else:
    print("success|")
PY
}

# Ожидает завершения задания или стабилизации файла.
# Аргументы: имя архива, полный путь, источник (watch по умолчанию или initial).
# Возвращает 0 при готовности, 1 при исчезновении/ошибке/тайм-ауте.
wait_stable() {
# name используется для логов и получения slug; src — фактический файл.
    local name="$1"
    local src="$2"
# initial — архив найден при запуске scanner; watch — архив замечен живым watcher.
    local source_type="${3:-watch}"
    local slug
    local line status detail
# Проверяем каждые 10 секунд, но не дольше 1800 секунд (30 минут).
    local interval=10
    local max_wait=1800
    local started now_elapsed
# Запоминаем последнюю ошибку API, чтобы не повторять одинаковое предупреждение в каждом цикле.
    local last_api_error="__none__"
# Предыдущие размер и mtime нужны для определения неизменности файла.
    local last_size=""
    local last_mtime=""
# Счётчик последовательных проверок с теми же атрибутами файла.
    local stable_checks=0
    local current_size current_mtime

# Убираем известные расширения архива, чтобы получить reference задания Supervisor.
    slug="${name%.tar.gz}"
    slug="${slug%.tar}"
    started=$(now)

# Цикл ожидания до одного из конечных исходов или тайм-аута.
    while true; do
# Если файл исчез во время ожидания, копировать уже нечего.
        if [ ! -f "${src}" ]; then
            bashio::log.yellow "  ⏭ Backup file no longer exists: ${name}"
            return 1
        fi

# Для initial проверка Supervisor пропускается: это архив из уже существующего набора.
        # Startup-scan files are not associated with a live Supervisor job.
        # Watcher files are checked against Supervisor first.
# Для первичного сканирования сразу переходим к проверке стабильности размера/mtime.
        if [ "${source_type}" = "initial" ]; then
            status="stable_check"
            detail=""
        else
# Для watch-записи запрашиваем состояние соответствующего задания Supervisor.
            line="$(query_backup_job "${slug}")"
# Пустой ответ не интерпретируется как успех — отмечаем его как ошибку проверки.
            if [ -z "${line}" ]; then
                status="error"
                detail="empty response from job query"
            else
# Разделяем строковый ответ API на статус и пояснение по первому символу-разделителю.
                status="${line%%|*}"
                detail="${line#*|}"
            fi
        fi

# Обрабатываем все возможные статусы запроса и состояния задания.
        case "${status}" in
# Supervisor подтвердил успешное завершение — файл можно копировать.
            success)
                return 0
                ;;
# Задание завершилось с ошибками: фиксируем причину и отказываемся от копирования.
            failed)
                bashio::log.red "  ✗ Backup job for ${name} finished with errors: ${detail}"
                return 1
                ;;
# Задание ещё выполняется; любые прежние признаки стабильности сбрасываются.
            pending)
                # Supervisor confirms that backup creation is still active.
                stable_checks=0
                last_size=""
                last_mtime=""
                ;;
# Задание не найдено либо это initial-файл: проверяем фактическую стабильность архива.
            notfound|stable_check)
# Предупреждаем о fallback-проверке только для watcher-событий и при изменении детали.
                if [ "${source_type}" != "initial" ] &&
                   [ "${detail}" != "${last_api_error}" ]; then
                    bashio::log.yellow "  ! Backup job not found in Supervisor; checking file stability"
                    last_api_error="${detail}"
                fi

# Получаем размер в байтах и время последнего изменения файла.
                current_size=$(stat -c %s "${src}" 2>/dev/null || echo "")
                current_mtime=$(stat -c %Y "${src}" 2>/dev/null || echo "")
# Если атрибуты не удалось получить, начинаем проверку стабильности заново.
                if [ -z "${current_size}" ] || [ -z "${current_mtime}" ]; then
                    stable_checks=0
                    last_size=""
                    last_mtime=""
# Совпадение размера и mtime с предыдущим циклом означает один интервал без изменений.
                elif [ "${current_size}" = "${last_size}" ] &&
                     [ "${current_mtime}" = "${last_mtime}" ]; then
                    stable_checks=$((stable_checks + 1))
                else
# Изменение хотя бы одного атрибута сбрасывает счётчик стабильности.
                    stable_checks=0
                fi
# Сохраняем текущие атрибуты для сравнения на следующем проходе.
                last_size="${current_size}"
                last_mtime="${current_mtime}"

# Одного неизменного интервала достаточно: между измерениями проходит interval=10 секунд.
                # One unchanged interval means the file has been stable for
                # 10 seconds. Do not add an arbitrary 60-second delay.
# При подтверждённой стабильности возвращаем управление вызывающей функции.
                if [ "${stable_checks}" -ge 1 ]; then
# В журнале различаем архив из стартового сканирования и архив от watcher.
                    if [ "${source_type}" = "initial" ]; then
                        bashio::log "  • Existing backup stable for 10 seconds"
                    else
                        bashio::log "  • Supervisor job not found; file stable for 10 seconds, proceeding with copy"
                    fi
                    return 0
                fi
                ;;
# Ошибка API не доказывает, что задания нет. Повторяем запрос, не считая архив готовым.
            error|*)
                # An API error is not proof that no job exists. Retry instead
                # of treating an unavailable API as a completed backup.
# Одинаковое сообщение об ошибке логируется только один раз подряд.
                if [ "${detail:-${status}}" != "${last_api_error}" ]; then
                    bashio::log.yellow "  ! Cannot verify backup job with Supervisor (${status}: ${detail:-}); retrying"
                    last_api_error="${detail:-${status}}"
                fi
# Пока API недоступен, сбрасываем накопленные признаки стабильности.
                stable_checks=0
                last_size=""
                last_mtime=""
                ;;
        esac

# Проверяем общий лимит ожидания независимо от текущего статуса.
        now_elapsed=$(($(now) - started))
# По достижении 30 минут прекращаем ожидание и возвращаем код 1.
        if [ "${now_elapsed}" -ge "${max_wait}" ]; then
            bashio::log.red "  ✗ Timed out waiting for backup job: ${name} (${max_wait}s)"
            return 1
        fi

# Пауза между проверками состояния задания/файла.
        sleep "${interval}"
    done
}
# Удаляет самые старые архивы, пока число копий не станет не больше MAX_COPIES.
cleanup_old() {
# Ноль или отрицательное значение отключает автоматическую очистку.
    [ "${MAX_COPIES}" -le 0 ] && return 0

    local count
# Считаем архивы целевого каталога, сортируя их по времени изменения (новые первыми).
    count=$(ls -1t "${TARGET_PATH}"/*.tar* 2>/dev/null | wc -l || echo 0)

# Пока архивов больше лимита, удаляем последний элемент отсортированного списка — самый старый.
    while [ "${count}" -gt "${MAX_COPIES}" ]; do
# Получаем путь к самому старому архиву.
        old=$(ls -1t "${TARGET_PATH}"/*.tar* | tail -n 1)
        bashio::log.yellow " • Removing old backup: $(basename "$old")"
# Удаляем файл и отправляем событие о его удалении.
        rm -f "$old"
        emit copy_service "{\"reason\":\"backup_deleted\",\"filename\":\"$(basename "$old")\"}"
        count=$((count - 1))
    done
}

# Проверяет, достаточно ли свободного места для архива заданного размера.
# suppress=1 отключает повторное событие storage_failed после первого предупреждения.
check_free_space() {
    local size="$1"
    local path="$2"
    local suppress="${3:-0}"

    local free
# df -B1 выдаёт свободное место в байтах; awk выбирает поле доступных байтов во второй строке.
    free=$(df -B1 "$path" | awk 'NR==2 {print $4}')

# Сравниваем доступное пространство с размером исходного архива.
    if [ "$free" -lt "$size" ]; then
        bashio::log.red "  ✗ Not enough space: $(human_size "$free") free, need $(human_size "$size")"

# При первом обнаружении нехватки места отправляем отдельное событие для Home Assistant.
        if [ "${suppress}" -eq 0 ]; then
            emit storage_failed "{\"reason\":\"device_error\",\"error\":\"no_space\",\"available\":${free},\"required\":${size}}"
        fi

# Код 1 сообщает вызывающему коду, что копирование сейчас невозможно.
        return 1
    fi

# Код 0 означает, что свободного места достаточно.
    return 0
}

# Полный цикл обработки одного архива.
# source_type влияет на ожидание: initial — проверка стабильности, watch — проверка задания Supervisor.
# Возвраты: 0 — обработан/уже существует; 1 — окончательный отказ; 2 — временно не хватает места.
copy_one() {

# src — исходный файл; source_type — тип происхождения записи очереди.
    local src="$1"
    local source_type="${2:-watch}"
    local name tmp size size_mb
    local wait_start wait_end wait_sec
    local copy_start copy_end copy_sec speed
    local COPY_TIMEOUT mount_path

# Выделяем имя файла и скрытый временный файл в целевом каталоге.
    name="$(basename "$src")"
    tmp="${TARGET_PATH}/.${name}.tmp"

# Проверка на дубли защищает от гонки scanner/watcher, когда один архив попал в очередь дважды.
    # A scanner/watcher race can enqueue the same file twice. The final
    # destination is only created after a successful copy, so it is safe
    # to skip an already-present destination.
# Если итоговый файл уже существует, повторное копирование не требуется.
    if [ -f "${TARGET_PATH}/${name}" ]; then
        bashio::log "  ⏭ Already copied, skipping: ${name}"
        return 0
    fi

# Логируем источник появления архива: первичный обход или новое событие.
    if [ "${source_type}" = "initial" ]; then
        bashio::log "Existing backup queued: ${name}"
    else
        bashio::log "New backup detected:  $(date '+%Y-%m-%d %H:%M:%S')"
    fi
    bashio::log "Backup file: ${name}"

# Этап 1: убедиться, что архив полностью создан и больше не изменяется.
    # -------------------------
    # backup job completion
    # -------------------------

# Для начального сканирования ожидаем стабильности существующего файла.
    if [ "${source_type}" = "initial" ]; then
        bashio::log "  • Waiting for existing backup file to become stable..."
    else
        bashio::log "  • Waiting for backup job to finish..."
    fi

# Замеряем длительность этапа ожидания.
    wait_start=$(now)
# При неуспешном ожидании не переходим к копированию: отправляем событие и возвращаем 1.
    if ! wait_stable "$name" "$src" "$source_type"; then
        wait_end=$(now)
        wait_sec=$((wait_end - wait_start))
        bashio::log.red "  ✗ Backup job did not finish successfully (${wait_sec}s) — skipping copy"
        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi
# Фиксируем момент окончания ожидания.
    wait_end=$(now)

    wait_sec=$((wait_end - wait_start))

# Считываем фактический размер архива; значение используется для проверки места и метрик.
    size=$(stat -c %s "$src" 2>/dev/null || echo 0)
    size_mb=$((size / 1048576))

# До копирования проверяем свободное место. Код 2 означает временную ситуацию — запись очереди сохраняется.
    if ! check_free_space "$size" "$TARGET_PATH" "${SPACE_WARNED}"; then
# Запоминаем, что нехватка места уже сообщалась, чтобы не спамить одинаковыми событиями.
        SPACE_WARNED=1
        bashio::log.yellow "  ⏭ Skipping copy due to insufficient space (will retry)"
        return 2
    fi

# После успешной проверки разрешаем отправить новое предупреждение при следующем эпизоде нехватки места.
    SPACE_WARNED=0

# Сообщаем, что файл готов к копированию, с учётом типа источника.
    if [ "${source_type}" = "initial" ]; then
        bashio::log "  • Existing backup ready (${wait_sec}s)"
    else
        bashio::log "  • Backup job finished (${wait_sec}s)"
    fi
# Событие copy_started содержит имя и размер архива для внешнего мониторинга.
    emit copy_service "{\"reason\":\"copy_started\",\"filename\":\"${name}\",\"size_bytes\":${size}}"

# Этап 2: копирование во временный файл, затем атомарное переименование в итоговое имя.
    # -------------------------
    # copy phase
    # -------------------------

    bashio::log "  • Copying..."

# Лимит копирования: размер в целых MiB плюс 120 секунд запаса.
    COPY_TIMEOUT=$(( size_mb + 120 ))

# Начинаем измерение скорости копирования.
    copy_start=$(now)

# timeout ограничивает длительность cp; --kill-after=10 даёт ещё 10 секунд перед принудительным завершением.
    if ! timeout --kill-after=10 "${COPY_TIMEOUT}" cp "$src" "$tmp"; then

# При неудаче удаляем временный файл, чтобы не оставить частичный архив.
    bashio::log.red "  ✗ Copy failed or stalled"
    rm -f "$tmp"

# Проверяем точку монтирования родительского каталога целевого пути.
        mount_path="$(dirname "${TARGET_PATH}")"

# Если хранилище отключено, отправляем storage_failed и завершаем процесс.
        if ! mountpoint -q "${mount_path}"; then
            bashio::log.red "  ✗ Target storage not mounted (${mount_path})"
            emit storage_failed "{\"reason\":\"device_error\",\"error\":\"Target device disconnected\"}"
            exit 1
        fi

# Если точка монтирования доступна, считаем сбой локальной ошибкой копирования и возвращаем 1.
        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi

# После успешного cp переносим временный файл на итоговое имя; это отделяет неполную копию от готовой.
    if ! mv "$tmp" "${TARGET_PATH}/${name}"; then
# Если финализация не удалась, удаляем временный файл и отправляем событие о неудаче.
        bashio::log.red "  ✗ Failed to finalize backup: unable to move temporary file into place"
        rm -f "$tmp"
        emit copy_service "{\"reason\":\"copy_failed\",\"filename\":\"${name}\"}"
        return 1
    fi

# Измеряем время завершившегося копирования.
    copy_end=$(now)
    copy_sec=$((copy_end - copy_start))
# Для защиты от деления на ноль минимальная длительность расчёта принимается равной одной секунде.
    [ "$copy_sec" -le 0 ] && copy_sec=1

# Средняя скорость вычисляется как байты / секунды.
    speed=$((size / copy_sec))

# Пишем итоговые метрики и отправляем событие copy_completed.
    bashio::log.green "  ✓ Done ($(human_size "$size")) in ${copy_sec}s ($(human_size "$speed")/s)"
    emit copy_service "{\"reason\":\"copy_completed\",\"filename\":\"${name}\",\"size_bytes\":${size},\"seconds\":${copy_sec},\"speed_bps\":${speed}}"

# После успешной копии применяем политику хранения MAX_COPIES.
    cleanup_old

# Успешная обработка одного архива.
    return 0
}

# Главный бесконечный цикл: читает очередь и последовательно обрабатывает её элементы.
# ---------------------------------------------------------
# main loop
# ---------------------------------------------------------

# Процесс постоянно обслуживает очередь; завершение не предусмотрено обычным сценарием.
while true; do
# Считываем первую запись, не удаляя её до определения результата обработки.
    queue_entry=$(queue_peek || true)

# Если запись пуста, проверяем, действительно ли очередь пустая.
    if [ -z "${queue_entry:-}" ]; then
# Непустая очередь с пустой первой строкой: удаляем некорректную строку и продолжаем.
        if [ -s "${QUEUE_FILE}" ]; then
            queue_drop_first
            continue
        fi

# При полностью пустой очереди ждём пять секунд перед следующей проверкой.
        sleep 5
        continue
    fi

# Поддерживаются типизированные записи initial/watch; старый формат — только путь — трактуется как watch.
    # Queue format: "initial<TAB>/path/to/file" or "watch<TAB>/path".
    # Legacy path-only entries are treated as watcher events for safety.
    queue_type=""
    file=""
# Разбираем поля по TAB: тип события и путь к архиву.
    IFS=$'\t' read -r queue_type file <<< "${queue_entry}"
# Если второго поля нет, считаем всю строку путём в старом формате.
    if [ -z "${file}" ]; then
        file="${queue_type}"
        queue_type="watch"
    fi
# Неизвестный тип приводим к watch, чтобы использовать безопасный сценарий проверки задания.
    case "${queue_type}" in
        initial|watch) ;;
        *) queue_type="watch" ;;
    esac

# Обрабатываем текущий архив; возвращаемый код определяет, удалять ли запись из очереди.
    copy_one "$file" "$queue_type"
# Сохраняем код возврата copy_one для последующего выбора поведения.
    rc=$?

# Разные коды возврата управляют подтверждением очереди и повтором.
    case "${rc}" in
# Успех: удаляем обработанную первую строку.
        0)
            queue_drop_first
            ;;
# Нехватка места: оставляем запись в очереди и повторяем попытку после паузы.
        2)
            bashio::log.yellow "  ⏸ Insufficient free space — retrying in ${SPACE_RETRY_DELAY}s"
            sleep "${SPACE_RETRY_DELAY}"
            ;;
        *)
# Остальные исходы считаются завершённой попыткой: запись удаляется, чтобы не блокировать очередь.
            queue_drop_first
            ;;
    esac
done
