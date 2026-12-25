#!/usr/bin/env bash

echo "HOOK START $(date) ARGS: $*" >> /config/addons_autoscripts/sort-hook.log 2>&1

# Transmission torrent-done hook для медиатек Jellyfin.
# Исходные файлы и торренты не удаляются.
# Копирование выполняется через rsync с сохранением структуры каталогов.

set -uo pipefail
shopt -s nocasematch

# ============================================================
# 1. НАСТРОЙКИ
# ============================================================

# Каталог для служебных файлов: журнала, блокировки и временных данных. Путь можно изменить под свою систему.
CONFIG_DIR="/config/addons_config/transmission"
LOG_FILE="$CONFIG_DIR/copy.log"
LOCK_FILE="$CONFIG_DIR/jellyfin-copy.lock"
SECRETS_FILE="/config/secrets.yaml"

# Локальный адрес RPC Transmission. Скрипт рассчитан на запуск там, где этот адрес доступен.
TRANSMISSION_RPC="http://127.0.0.1:9091/transmission/rpc"

# Минимальный резерв свободного места: 1 GiB
MIN_FREE_SPACE=1073741824

# Ограничение скорости копирования rsync. Примеры: 30M, 50M, 0 (без ограничения)
RSYNC_BWLIMIT="30M"

# Jellyfin ItemId
# ItemId медиатек можно посмотреть в логе при запуске teletorent
# Замените значения на свои: TeleTorrent выводит их вместе с метками в лог.
ID_CARTOONS="64449f2ad02988a6dbfb8c16b2fe5fec"
ID_MOVIES="b853ad1780b36e82af77f6d2445b7c22"
ID_SERIES="e87b1123b76f6061f95c3d6d4b8f564c"
ID_MUSIC="4f0f2b090066ebab07e7c41b7e565b11"
ID_COLLECTIONS="f21326a01c92f966d2514d8508b652e3"

NL=$'\n'

# Создаём каталог служебных файлов, если он ещё не существует.
mkdir -p "$CONFIG_DIR" || exit 1

# ============================================================
# 2. СЛУЖЕБНЫЕ ФУНКЦИИ
# ============================================================

# Записывает сообщение в журнал с датой и временем.
log() {
    printf '%s: %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$*" >> "$LOG_FILE"
}

# Отделяет крупные этапы выполнения визуальными разделителями в журнале.
log_section() {
    log "========================================"
    log "$*"
    log "========================================"
}

# Переводит размер из байтов в удобный формат; awk используется как запасной вариант для numfmt.
human_size() {
    numfmt --to=iec --format='%.2f' "$1" 2>/dev/null || \
        awk -v n="$1" '
        BEGIN {
            split("B KiB MiB GiB TiB",u)
            i=1
            while(n>=1024 && i<5) {
                n/=1024
                i++
            }
            printf "%.2f %s",n,u[i]
        }'
}

# Преобразует количество секунд в часы, минуты и секунды.
format_duration() {
    local n="$1"
    local h=$((n / 3600))
    local m=$(((n % 3600) / 60))
    local s=$((n % 60))

    if (( h > 0 )); then
        printf '%d ч %02d мин %02d сек' "$h" "$m" "$s"
    elif (( m > 0 )); then
        printf '%d мин %02d сек' "$m" "$s"
    else
        printf '%d сек' "$s"
    fi
}

# Читает значение указанного ключа из secrets.yaml. Сами секреты в скрипте не хранятся.
# Используется если необходим, например telegram.
get_secret() {
    local key="$1"

    [[ -r "$SECRETS_FILE" ]] || return 0

    sed -nE \
        "s/^[[:space:]]*${key}:[[:space:]]*['\"]?([^'\"]*)['\"]?[[:space:]]*$/\1/p" \
        "$SECRETS_FILE" | head -n 1
}

# ============================================================
# 3. TELEGRAM
# ============================================================
# Examples SECRETS_FILE:
# telegram_api: "8123456789:AAExmplE-T0Ken_9y_LiK3tHi5FoRBot"
# chat_id_is:    123456789
# proxy_soc:     socks5://192.168.1.5:1080
# ============================================================

# Загружаем настройки Telegram. Если токен или chat_id не заданы, скрипт продолжит работу без уведомлений.
BOT_TOKEN="$(get_secret telegram_apikey)"
CHAT_ID="$(get_secret chat_id_is)"
PROXY="$(get_secret proxy_soc)"

# Отправляет сообщение в Telegram. Ошибка уведомления не должна отменять результат копирования.
send_telegram() {
    local message="$1"
    local proxy_url=""
    local rc

    log "Telegram: подготовка уведомления"

    if [[ -z "$BOT_TOKEN" || -z "$CHAT_ID" ]]; then
        log "Telegram: отсутствует BOT_TOKEN или CHAT_ID"
        return 0
    fi

    if ! command -v curl >/dev/null 2>&1; then
        log "Telegram: curl не найден"
        return 1
    fi

    # Для SOCKS5 используем socks5h: DNS-запросы также проходят через прокси.
    proxy_url="${PROXY/socks5:\/\//socks5h://}"

    local response
    response="$(mktemp)" || return 1

    # Общие параметры curl: не показывать прогресс, выводить ошибки и ограничивать время ожидания.
    local -a args=(
        --silent
        --show-error
        --fail
        --max-time 30
    )

    if [[ -n "$proxy_url" ]]; then
        args+=(--proxy "$proxy_url")
        log "Telegram: используется прокси"
    else
        log "Telegram: прямое соединение"
    fi

    curl "${args[@]}" \
        -o "$response" \
        --data-urlencode "chat_id=$CHAT_ID" \
        --data-urlencode "text=$message" \
        "https://api.telegram.org/bot${BOT_TOKEN}/sendMessage"

    rc=$?

    if (( rc == 0 )); then
        if jq -e '.ok == true' "$response" >/dev/null 2>&1; then
            log "Telegram: уведомление успешно отправлено"
        else
            log "Telegram: API вернул ошибку: $(cat "$response")"
            rc=1
        fi
    else
        log "Telegram: ошибка отправки, код curl=$rc"
        log "Telegram: ответ: $(cat "$response")"
    fi

    rm -f "$response"

    log "Telegram: завершение, код=$rc"

    return "$rc"
}

# ============================================================
# 4. ВРЕМЕННЫЕ ФАЙЛЫ И ОЧИСТКА
# ============================================================

RPC_HEADERS=""
RPC_BODY=""
RPC_ERROR=""
FILE_LIST=""
ALL_FILES=""

# Удаляет временные файлы, созданные для ответов RPC и списков файлов.
cleanup() {
    log "Очистка временных файлов"

    [[ -n "$RPC_HEADERS" ]] && rm -f "$RPC_HEADERS"
    [[ -n "$RPC_BODY" ]] && rm -f "$RPC_BODY"
    [[ -n "$RPC_ERROR" ]] && rm -f "$RPC_ERROR"
    [[ -n "$FILE_LIST" ]] && rm -f "$FILE_LIST"
    [[ -n "$ALL_FILES" ]] && rm -f "$ALL_FILES"
}

# Вызываем очистку автоматически при любом завершении скрипта.
trap cleanup EXIT

# ============================================================
# 5. ОБРАБОТКА ОШИБОК
# ============================================================

# Единая обработка критических ошибок: запись контекста в лог, уведомление и выход с кодом 1.
fail() {
    local msg="$1"

    log_section "FATAL ERROR"
    log "ОШИБКА: $msg"

    log "Torrent: ${TR_TORRENT_NAME:-неизвестен}"
    log "Source: ${SOURCE_PATH:-не определён}"
    log "Destination: ${DEST_DIR:-не определён}"

    send_telegram \
        "⚠️ Transmission${NL}${NL}Торрент: ${TR_TORRENT_NAME:-неизвестен}${NL}${NL}$msg" \
        || true

    log "Скрипт завершён с ошибкой"

    exit 1
}

# ============================================================
# 6. НАЧАЛО РАБОТЫ
# ============================================================

# Запоминаем время начала, чтобы в конце посчитать длительность всей операции.
SCRIPT_START=$(date +%s)

log_section "START"

log "Версия скрипта: Jellyfin rsync mover"
log "Дата запуска: $(date '+%Y-%m-%d %H:%M:%S %Z')"
log "PID: $$"

log "Transmission ID: ${TR_TORRENT_ID:-не передан}"
log "Transmission HASH: ${TR_TORRENT_HASH:-не передан}"
log "Transmission NAME: ${TR_TORRENT_NAME:-не передан}"
log "Transmission DIR: ${TR_TORRENT_DIR:-не передан}"

# ============================================================
# 7. ПРОВЕРКА ПАРАМЕТРОВ
# ============================================================

log_section "CONFIGURATION CHECK"

# Transmission передаёт сведения о завершённом торренте через переменные окружения.
# Инициализируем их, если они не заданы.
: "${TR_TORRENT_DIR:=}"
: "${TR_TORRENT_NAME:=}"
: "${TR_TORRENT_HASH:=}"

[[ -n "$TR_TORRENT_DIR" ]] ||
    fail "Не передан TR_TORRENT_DIR"

[[ -n "$TR_TORRENT_NAME" ]] ||
    fail "Не передан TR_TORRENT_NAME"

[[ "$TR_TORRENT_HASH" =~ ^[a-fA-F0-9]{40}$ ]] ||
    fail "TR_TORRENT_HASH отсутствует или имеет неверный формат"

# Формируем полный путь к данным торрента из каталога загрузки и имени торрента.
SOURCE_PATH="${TR_TORRENT_DIR%/}/$TR_TORRENT_NAME"

log "Source: $SOURCE_PATH"

# Проверка обязательных команд

# Проверяем наличие всех внешних утилит до начала обработки торрента.
for cmd in curl jq rsync flock find stat df mktemp; do
    if command -v "$cmd" >/dev/null 2>&1; then
        log "Проверка команды $cmd: OK"
    else
        fail "Не найдена обязательная команда: $cmd"
    fi
done

# ============================================================
# 8. ПРОВЕРКА ИСТОЧНИКА
# ============================================================

log_section "SOURCE CHECK"

if [[ -e "$SOURCE_PATH" ]]; then
    log "Источник найден"
else
    fail "Источник торрента не найден: $SOURCE_PATH"
fi

if [[ -d "$SOURCE_PATH" ]]; then
    log "Тип источника: каталог"
else
    log "Тип источника: одиночный файл"
fi

# ============================================================
# 9. БЛОКИРОВКА ПАРАЛЛЕЛЬНОГО КОПИРОВАНИЯ
# ============================================================

log_section "LOCK"

# Открываем файл блокировки, чтобы несколько экземпляров не копировали данные одновременно.
exec 200>"$LOCK_FILE"

log "Ожидание блокировки..."

# Получаем эксклюзивную блокировку. Если другой запуск уже работает, ждём его завершения.
flock 200

log "Блокировка получена"
log "Lock PID: $$"

# ============================================================
# 10. TRANSMISSION RPC
# ============================================================

log_section "TRANSMISSION RPC"

log "RPC URL: $TRANSMISSION_RPC"
log "Запрос Session ID"

# Создаём временные файлы для HTTP-заголовков, RPC-ответа и ошибок curl.
RPC_HEADERS="$(mktemp)"
RPC_BODY="$(mktemp)"
RPC_ERROR="$(mktemp)"

# Первый RPC-запрос получает Session ID Transmission. Заголовки и тело ответа сохраняются отдельно.
RPC_HTTP_CODE=$(curl -sS \
    -D "$RPC_HEADERS" \
    -o "$RPC_BODY" \
    -w '%{http_code}' \
    -X POST "$TRANSMISSION_RPC" \
    -H 'Content-Type: application/json' \
    --data '{"method":"session-get"}' \
    2>"$RPC_ERROR")

RPC_CURL_RESULT=$?

log "Session-get curl result: $RPC_CURL_RESULT"
log "Session-get HTTP result: $RPC_HTTP_CODE"

# Извлекаем X-Transmission-Session-Id из HTTP-заголовков.
SESSION_ID=$(awk '
    tolower($1) == "x-transmission-session-id:" {
        gsub("\r", "", $2)
        print $2
        exit
    }
' "$RPC_HEADERS")

if [[ -n "$SESSION_ID" ]]; then
    log "Transmission Session ID получен"
else
    fail "Не удалось получить Transmission Session ID: $(cat "$RPC_ERROR")"
fi

# Получаем информацию о торренте

# Запрашиваем у Transmission имя, hash и метки торрента по его hash.
log "Запрос torrent-get"
log "Torrent HASH: $TR_TORRENT_HASH"

: > "$RPC_ERROR"

# Второй RPC-запрос получает сведения о конкретном торренте по hash с использованием Session ID.
RPC_HTTP_CODE=$(curl -sS \
    -o "$RPC_BODY" \
    -w '%{http_code}' \
    -X POST "$TRANSMISSION_RPC" \
    -H 'Content-Type: application/json' \
    -H "X-Transmission-Session-Id: $SESSION_ID" \
    --data "{\"method\":\"torrent-get\",\"arguments\":{\"ids\":[\"$TR_TORRENT_HASH\"],\"fields\":[\"name\",\"hashString\",\"labels\"]}}" \
    2>"$RPC_ERROR")

RPC_CURL_RESULT=$?

log "Torrent-get curl result: $RPC_CURL_RESULT"
log "Torrent-get HTTP result: $RPC_HTTP_CODE"

if (( RPC_CURL_RESULT != 0 )) || [[ "$RPC_HTTP_CODE" != "200" ]]; then
    fail "Transmission torrent-get завершился ошибкой: $(cat "$RPC_ERROR")"
fi

if ! jq -e \
    '.result == "success" and (.arguments.torrents | length == 1)' \
    "$RPC_BODY" >/dev/null 2>&1; then

    fail "Transmission не вернул сведения о торренте: $(cat "$RPC_BODY")"
fi

# Разбираем JSON-ответ и извлекаем имя, hash и список меток.
RPC_NAME=$(jq -r '.arguments.torrents[0].name // empty' "$RPC_BODY")
RPC_HASH=$(jq -r '.arguments.torrents[0].hashString // empty' "$RPC_BODY")
ALL_LABELS=$(jq -c '.arguments.torrents[0].labels // []' "$RPC_BODY")

log "RPC Torrent Name: $RPC_NAME"
log "RPC Torrent Hash: $RPC_HASH"
log "Transmission Labels: $ALL_LABELS"

if [[ "$RPC_HASH" != "$TR_TORRENT_HASH" ]]; then
    fail "Хеш торрента в RPC не совпадает с переданным хешем"
fi

# ============================================================
# 11. ОПРЕДЕЛЕНИЕ МЕТКИ JELLYFIN
# ============================================================

log_section "JELLYFIN LABEL CHECK"

# Оставляем только строковые метки с префиксом jf_. Остальные метки Transmission не участвуют в выборе медиатеки.
mapfile -t JF_LABELS < <(
    jq -r '
        .arguments.torrents[0].labels[]?
        | select(type == "string" and startswith("jf_"))
    ' "$RPC_BODY"
)

LABEL_COUNT=${#JF_LABELS[@]}

log "Найдено меток Jellyfin: $LABEL_COUNT"

# Если метки Jellyfin нет, целевой каталог определить нельзя. Ничего не копируем и завершаем работу штатно.
if (( LABEL_COUNT == 0 )); then
    log "Пропуск: метка Jellyfin отсутствует"
    log "Все метки: $ALL_LABELS"

    send_telegram \
        "ℹ️ Transmission${NL}${NL}Торрент: $TR_TORRENT_NAME${NL}${NL}Пропуск: нет метки медиатеки Jellyfin." \
        || true

    exit 0
fi

# Несколько меток Jellyfin дают неоднозначный результат, поэтому скрипт прекращает работу с ошибкой.
if (( LABEL_COUNT > 1 )); then
    fail "Обнаружено несколько меток Jellyfin: $ALL_LABELS"
fi

TORRENT_LABEL="${JF_LABELS[0]}"
# Удаляем префикс jf_ и получаем ItemId для сопоставления с настройками ниже.
LIBRARY_ID="${TORRENT_LABEL#jf_}"

log "Torrent label: $TORRENT_LABEL"
log "Library ItemId: $LIBRARY_ID"

# ============================================================
# 12. МАРШРУТИЗАЦИЯ МЕДИАТЕКИ
# ============================================================

log_section "LIBRARY ROUTING"

LIBRARY_NAME=""
DEST_ROOT=""
MEDIA_KIND=""

# По ItemId выбираем название медиатеки, каталог назначения и тип файлов.
case "$LIBRARY_ID" in

    "$ID_CARTOONS")
        LIBRARY_NAME="Мультфильмы"
        DEST_ROOT="/mnt/dlna/cartoons"
        MEDIA_KIND="video"
        ;;

    "$ID_MOVIES")
        LIBRARY_NAME="Фильмы"
        DEST_ROOT="/mnt/dlna/movies"
        MEDIA_KIND="video"
        ;;

    "$ID_SERIES")
        LIBRARY_NAME="Сериалы"
        DEST_ROOT="/mnt/dlna/series"
        MEDIA_KIND="video"
        ;;

    "$ID_MUSIC")
        LIBRARY_NAME="Музыка"
        DEST_ROOT="/mnt/dlna/music"
        MEDIA_KIND="audio"
        ;;

    "$ID_COLLECTIONS")
        log "Пропуск: медиатека Коллекции"
        log "Коллекции не имеют физического каталога назначения"

        send_telegram \
            "ℹ️ Transmission${NL}${NL}Торрент: $TR_TORRENT_NAME${NL}${NL}Пропуск: медиатека «Коллекции»." \
            || true

        exit 0
        ;;

    *)
        fail "Неизвестный ItemId медиатеки: $LIBRARY_ID"
        ;;

esac

log "Library name: $LIBRARY_NAME"
log "Library ItemId: $LIBRARY_ID"
log "Media kind: $MEDIA_KIND"
log "Destination root: $DEST_ROOT"

# ============================================================
# 13. ПРОВЕРКА КАТАЛОГА НАЗНАЧЕНИЯ
# ============================================================

log_section "DESTINATION CHECK"

# Проверяем, что корневой каталог медиатеки существует и доступен для записи.
[[ -d "$DEST_ROOT" ]] ||
    fail "Корневой каталог медиатеки не существует: $DEST_ROOT"

[[ -w "$DEST_ROOT" ]] ||
    fail "Нет прав на запись в каталог: $DEST_ROOT"

log "Каталог назначения существует"
log "Права на запись: OK"

# Имя торрента — отдельная папка

# Создаём отдельную папку для торрента внутри выбранной медиатеки и очищаем имя от управляющих символов.
TORRENT_FOLDER="$(basename -- "$TR_TORRENT_NAME")"
TORRENT_FOLDER="${TORRENT_FOLDER//\//_}"
TORRENT_FOLDER="$(printf '%s' "$TORRENT_FOLDER" | tr -d '\000-\037')"

[[ -n "$TORRENT_FOLDER" && "$TORRENT_FOLDER" != "." && "$TORRENT_FOLDER" != ".." ]] ||
    fail "Некорректное имя папки торрента"

DEST_DIR="$DEST_ROOT/$TORRENT_FOLDER"

log "Torrent folder: $TORRENT_FOLDER"
log "Final destination: $DEST_DIR"

if mkdir -p "$DEST_DIR"; then
    log "Каталог торрента создан или уже существует"
else
    fail "Не удалось создать каталог: $DEST_DIR"
fi

# ============================================================
# 14. ПОИСК МЕДИАФАЙЛОВ
# ============================================================

log_section "MEDIA SCAN"

# Временный список подходящих файлов хранится с NUL-разделителями: так безопаснее обрабатывать необычные имена.
FILE_LIST="$(mktemp)"
ALL_FILES="$(mktemp)"

# Для видео и аудио используются разные наборы расширений. Включены также субтитры и сопутствующие файлы.
if [[ "$MEDIA_KIND" == "video" ]]; then

    MEDIA_REGEX='\.(mkv|mp4|m4v|avi|mov|wmv|flv|webm|mpg|mpeg|ts|m2ts|mts|3gp|ogv|vob|iso|srt|ass|ssa|sub|idx|sup|vtt|smi|nfo|jpg|jpeg|png|webp|tbn)$'

else

    MEDIA_REGEX='\.(flac|mp3|m4a|aac|ogg|opus|oga|wav|wma|aiff|aif|ape|alac|wv|mpc|mid|midi|cue|m3u|m3u8|pls|lrc|nfo|jpg|jpeg|png|webp)$'

fi

log "Тип медиатеки: $MEDIA_KIND"
log "Начало сканирования источника"

if [[ -d "$SOURCE_PATH" ]]; then

    log "Режим: каталог с вложенными папками"

    if ! find "$SOURCE_PATH" -type f -print0 > "$ALL_FILES" 2>> "$LOG_FILE"; then
        fail "Ошибка сканирования исходного каталога"
    fi

    while IFS= read -r -d '' candidate; do

        # Получаем относительный путь файла внутри каталога торрента, чтобы сохранить структуру папок при копировании.
        REL_PATH="${candidate#"$SOURCE_PATH"/}"

        if [[ "$REL_PATH" =~ $MEDIA_REGEX ]]; then
            printf '%s\0' "$REL_PATH" >> "$FILE_LIST"
            log "Подходящий файл: $REL_PATH"
        else
            log "Пропуск по типу файла: $REL_PATH"
        fi

    done < "$ALL_FILES"

    RSYNC_SOURCE="$SOURCE_PATH/"

else

    log "Режим: одиночный файл"

    if [[ "$SOURCE_PATH" =~ $MEDIA_REGEX ]]; then

        printf '%s\0' "$(basename -- "$SOURCE_PATH")" > "$FILE_LIST"
        RSYNC_SOURCE="$(dirname -- "$SOURCE_PATH")/"

        log "Файл соответствует типу медиатеки"

    else

        log "Пропуск: неподходящий тип файла"

        send_telegram \
            "ℹ️ Transmission${NL}${NL}Торрент: $TR_TORRENT_NAME${NL}${NL}Подходящих файлов не найдено." \
            || true

        exit 0

    fi

fi

# Подсчитываем количество файлов в NUL-разделённом списке.
FILE_COUNT=$(tr -cd '\000' < "$FILE_LIST" | wc -c | tr -d ' ')

log "Сканирование завершено"
log "Количество подходящих файлов: $FILE_COUNT"

if (( FILE_COUNT == 0 )); then

    log "Подходящие файлы отсутствуют"

    send_telegram \
        "ℹ️ Transmission${NL}${NL}Торрент: $TR_TORRENT_NAME${NL}Медиатека: $LIBRARY_NAME${NL}${NL}Подходящих файлов не найдено." \
        || true

    exit 0

fi

# ============================================================
# 15. ПОДСЧЁТ РАЗМЕРОВ ФАЙЛОВ
# ============================================================

log_section "FILE SIZE ANALYSIS"

# До копирования подсчитываем общий объём выбранных файлов.
TOTAL_BYTES=0
FILE_INDEX=0

# После копирования проверяем каждый файл: он должен существовать в назначении и иметь исходный размер.
while IFS= read -r -d '' relpath; do

    FILE_INDEX=$((FILE_INDEX + 1))

    FILE_SIZE=$(stat -c '%s' "$RSYNC_SOURCE$relpath" 2>/dev/null) ||
        fail "Не удалось определить размер: $relpath"

    TOTAL_BYTES=$((TOTAL_BYTES + FILE_SIZE))

    log "[$FILE_INDEX/$FILE_COUNT] $relpath"
    log "Размер файла: $(human_size "$FILE_SIZE")"

done < "$FILE_LIST"

log "Всего файлов: $FILE_COUNT"
log "Общий размер: $(human_size "$TOTAL_BYTES")"

# ============================================================
# 16. ПРОВЕРКА СВОБОДНОГО МЕСТА
# ============================================================

log_section "DISK SPACE CHECK"

log "Проверяем файловую систему: $DEST_ROOT"

# Определяем свободное место на файловой системе, где расположен каталог назначения.
FREE_BYTES=$(df -B1 "$DEST_ROOT" | awk 'NR==2 {print $4}')

[[ "$FREE_BYTES" =~ ^[0-9]+$ ]] ||
    fail "Не удалось определить свободное место"

# Требуем место под все файлы плюс резерв, заданный в настройках.
REQUIRED_BYTES=$((TOTAL_BYTES + MIN_FREE_SPACE))

log "Размер файлов: $(human_size "$TOTAL_BYTES")"
log "Резерв: $(human_size "$MIN_FREE_SPACE")"
log "Требуется: $(human_size "$REQUIRED_BYTES")"
log "Свободно: $(human_size "$FREE_BYTES")"

if (( FREE_BYTES < REQUIRED_BYTES )); then

    fail "Недостаточно места. Нужно $(human_size "$REQUIRED_BYTES"), свободно $(human_size "$FREE_BYTES")."

fi

log "Проверка свободного места пройдена"

# ============================================================
# 17. КОПИРОВАНИЕ RSYNC
# ============================================================

log_section "RSYNC START"

START_TIME=$(date +%s)

log "Источник: $RSYNC_SOURCE"
log "Назначение: $DEST_DIR"
log "Файлов: $FILE_COUNT"
log "Размер: $(human_size "$TOTAL_BYTES")"
log "Метод: rsync"
log "Проверка содержимого: встроенная проверка передачи rsync"
log "Ограничение скорости: ${RSYNC_BWLIMIT}"
log "Сохранение структуры каталогов: enabled"
log "Удаление исходников: disabled"

log "Запуск rsync"

# Копируем только файлы из подготовленного списка, сохраняя относительные пути. Исходные данные не удаляются.
if rsync \
    -rlt \
    --partial \
    --partial-dir=.rsync-partial \
    --bwlimit="$RSYNC_BWLIMIT" \
    --from0 \
    --files-from="$FILE_LIST" \
    --human-readable \
    --itemize-changes \
    --stats \
    --out-format='%i %n%L' \
    "$RSYNC_SOURCE" \
    "$DEST_DIR/" >> "$LOG_FILE" 2>&1; then

    RSYNC_STATUS=0

else

    RSYNC_STATUS=$?

fi

END_TIME=$(date +%s)
ELAPSED=$((END_TIME - START_TIME))

log "Rsync завершился"
log "Rsync exit code: $RSYNC_STATUS"
log "Время копирования: $(format_duration "$ELAPSED")"

# Ненулевой код rsync означает ошибку копирования; частичные данные сохраняются для возможного продолжения.
if (( RSYNC_STATUS != 0 )); then

    fail "rsync завершился с кодом $RSYNC_STATUS. Незавершённые данные сохранены для возможного продолжения."

fi

# ============================================================
# 18. ПРОВЕРКА РЕЗУЛЬТАТОВ КОПИРОВАНИЯ
# ============================================================

log_section "COPY VERIFICATION"

COPIED_BYTES=0
VERIFIED_COUNT=0

# После копирования проверяем каждый файл: он должен существовать в назначении и иметь исходный размер.
while IFS= read -r -d '' relpath; do

    log "Проверка файла: $relpath"

    SRC_SIZE=$(stat -c '%s' "$RSYNC_SOURCE$relpath" 2>/dev/null) ||
        fail "Исходный файл исчез: $relpath"

    DST_SIZE=$(stat -c '%s' "$DEST_DIR/$relpath" 2>/dev/null) ||
        fail "Файл назначения отсутствует: $relpath"

    # Если размеры не совпадают, копирование не считается успешным.
    if [[ "$SRC_SIZE" != "$DST_SIZE" ]]; then

        fail "Размеры не совпадают: $relpath. Источник=$SRC_SIZE, назначение=$DST_SIZE"

    fi

    log "Проверка размера пройдена: $(human_size "$DST_SIZE")"
    log "Файл присутствует в назначении и имеет размер, совпадающий с источником"

    COPIED_BYTES=$((COPIED_BYTES + DST_SIZE))
    VERIFIED_COUNT=$((VERIFIED_COUNT + 1))

done < "$FILE_LIST"

log "Проверено файлов: $VERIFIED_COUNT/$FILE_COUNT"
log "Проверенный размер: $(human_size "$COPIED_BYTES")"

# ============================================================
# 19. ИТОГОВАЯ СТАТИСТИКА
# ============================================================

SCRIPT_END=$(date +%s)
TOTAL_TIME=$((SCRIPT_END - SCRIPT_START))

log_section "FINAL SUMMARY"

log "Torrent: $TR_TORRENT_NAME"
log "Hash: $TR_TORRENT_HASH"
log "Медиатека: $LIBRARY_NAME"
log "ItemId: $LIBRARY_ID"
log "Источник: $SOURCE_PATH"
log "Назначение: $DEST_DIR"
log "Файлов найдено: $FILE_COUNT"
log "Файлов проверено: $VERIFIED_COUNT"
log "Проверенный размер: $(human_size "$COPIED_BYTES")"
log "Время копирования: $(format_duration "$ELAPSED")"
log "Общее время: $(format_duration "$TOTAL_TIME")"
log "Ошибок: 0"

# ============================================================
# 20. TELEGRAM REPORT
# ============================================================

log_section "TELEGRAM REPORT"

# Формируем итоговое уведомление с медиатекой, количеством файлов, объёмом и временем копирования.
MESSAGE="✅ Transmission${NL}${NL}"
MESSAGE+="Торрент: $TR_TORRENT_NAME${NL}"
MESSAGE+="Медиатека: $LIBRARY_NAME${NL}"
MESSAGE+="Файлов проверено: $VERIFIED_COUNT${NL}"
MESSAGE+="Размер: $(human_size "$COPIED_BYTES")${NL}"
MESSAGE+="Время: $(format_duration "$ELAPSED")${NL}"
MESSAGE+="${NL}Каталог: $DEST_DIR"

send_telegram "$MESSAGE" || true

# ============================================================
# 21. ЗАВЕРШЕНИЕ
# ============================================================

log_section "DONE"

log "Скрипт завершён успешно"
log "Исходные файлы не изменялись"
log "Исходный торрент не удалялся"
log "========================================"

exit 0
