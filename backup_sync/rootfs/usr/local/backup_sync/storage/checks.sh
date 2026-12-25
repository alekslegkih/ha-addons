#!/command/with-contenv bashio
# Скрипт предназначен для выполнения внутри окружения Home Assistant add-on.
# Bashio предоставляет дополнительные команды для чтения конфигурации и журналирования.
# shellcheck shell=bash
# Подсказка статическому анализатору: синтаксис файла — Bash.

# Строгий режим Bash:
# -e          — завершать выполнение при ошибке команды (с учётом контекста выполнения);
# -u          — считать использование неустановленной переменной ошибкой;
# -o pipefail — считать конвейер завершившимся с ошибкой, если ошибка была хотя бы в одной его команде.
set -euo pipefail

# ------------------------------------------------------------------
# Разрешение имени устройства в системный путь
# ------------------------------------------------------------------

# resolve_device() принимает значение DEVICE из конфигурации и пытается
# определить соответствующее блочное устройство Linux.
#
# Параметр:
#   $1 — одно из значений, по которому можно найти устройство:
#        имя/путь устройства, LABEL файловой системы или UUID.
#
# Результат:
#   При успехе печатает найденный путь в stdout и возвращает код 0.
#   При неоднозначном результате или отсутствии устройства возвращает код 1.
#
# Важно: путь печатается через printf, поэтому вызывающий код может получить
# его через command substitution: device="$(resolve_device "$DEVICE")".
resolve_device() {
    # Локальные переменные функции:
    # input   — исходное значение, переданное первым аргументом;
    # path    — проверяемый или найденный путь к блочному устройству;
    # matches — список устройств, найденных blkid;
    # count   — количество непустых строк в списке matches.
    local input="$1"
    local path
    local matches
    local count

    # Диагностируем исходное значение, по которому выполняется поиск.
    log_debug "resolve_device(): input=${input}"

    # ----------------------------------------------------------
    # 1. Проверка прямого пути /dev/<значение>
    # ----------------------------------------------------------

    # Сначала трактуем входное значение как имя устройства внутри /dev.
    # Например, для input="sda1" будет проверяться /dev/sda1.
    path="/dev/${input}"
    log_debug "Checking direct path=${path}"

    # Оператор -b проверяет, существует ли путь и является ли он блочным устройством.
    # Для дисков и разделов Linux это ожидаемый тип специального файла.
    if [ -b "${path}" ]; then
        log_debug "Resolved to ${path} (direct)"

        # Выводим найденный путь в stdout — это основной результат функции.
        printf '%s\n' "${path}"

        # Код 0 сообщает вызывающей стороне об успешном разрешении устройства.
        return 0
    fi

    # ----------------------------------------------------------
    # 2. Поиск по LABEL файловой системы
    # ----------------------------------------------------------

    # blkid ищет устройство, у которого LABEL совпадает с input.
    # -t LABEL=... — условие поиска по метке;
    # -o device   — вывести путь к устройству.
    # stderr перенаправляется в /dev/null, чтобы не показывать сообщения blkid.
    # Конструкция `|| true` не позволяет ненулевому коду blkid прервать скрипт
    # при включённом set -e; отсутствие совпадений обрабатывается ниже.
    matches="$(blkid -t LABEL="${input}" -o device 2>/dev/null || true)"

    # Считаем только непустые строки результата.
    # sed удаляет пустые строки, wc -l подсчитывает оставшиеся строки.
    count="$(printf "%s\n" "${matches}" | sed '/^$/d' | wc -l)"

    # Если одной метке соответствуют несколько устройств, выбор становится неоднозначным.
    if [ "${count}" -gt 1 ]; then
        bashio::log.red "Multiple devices found with LABEL=${input}"

        # Выводим каждое найденное устройство отдельной строкой.
        # read -r читает строку без специальной обработки обратных слешей.
        # Конвейер используется здесь только для вывода списка в журнал.
        printf "%s\n" "${matches}" | while read -r dev; do
            bashio::log.red "  ${dev}"
        done

        # Пользователю предлагается UUID как другой идентификатор устройства.
        bashio::log.red "Please use UUID instead."

        # Возвращаем ошибку: автоматически выбирать одно из устройств нельзя.
        return 1
    fi

    # Если найдено ровно одно совпадение по LABEL, проверяем стандартную ссылку
    # Linux udev, которая связывает метку файловой системы с устройством.
    if [ "${count}" -eq 1 ]; then
        path="/dev/disk/by-label/${input}"

        # Проверяем, что ссылка существует и указывает на блочное устройство.
        if [ -b "${path}" ]; then
            log_debug "Resolved via LABEL to ${path}"
            printf '%s\n' "${path}"
            return 0
        fi
    fi

    # ----------------------------------------------------------
    # 3. Поиск по UUID файловой системы
    # ----------------------------------------------------------

    # Если прямой путь и LABEL не дали результата, ищем устройство по UUID.
    # UUID — уникальный идентификатор файловой системы, обычно более точный,
    # чем LABEL, который может повторяться.
    matches="$(blkid -t UUID="${input}" -o device 2>/dev/null || true)"
    count="$(printf "%s\n" "${matches}" | sed '/^$/d' | wc -l)"

    # Несколько совпадений по UUID также считаются неоднозначным результатом.
    if [ "${count}" -gt 1 ]; then
        bashio::log.red "Multiple devices found with UUID=${input}"

        # Показываем все устройства, которые blkid связал с этим UUID.
        printf "%s\n" "${matches}" | while read -r dev; do
            bashio::log.red "  ${dev}"
        done

        return 1
    fi

    # При одном совпадении используем стандартный путь udev по UUID.
    if [ "${count}" -eq 1 ]; then
        path="/dev/disk/by-uuid/${input}"

        # Убеждаемся, что полученный путь действительно является блочным устройством.
        if [ -b "${path}" ]; then
            log_debug "Resolved via UUID to ${path}"
            printf '%s\n' "${path}"
            return 0
        fi
    fi

    # Ни один из трёх способов не позволил получить подходящее блочное устройство.
    log_debug "resolve_device(): no matching block device found"
    return 1
}


# ------------------------------------------------------------------
# Определение принадлежности устройства системному диску Home Assistant
# ------------------------------------------------------------------

# is_system_device() выясняет, находится ли выбранное устройство на том же
# физическом диске, что и раздел данных Home Assistant.
#
# Параметр:
#   $1 — путь к проверяемому блочному устройству.
#
# Коды возврата образуют отдельный контракт функции:
#   0 — выбранное устройство относится к системному диску Home Assistant;
#   1 — выбранное устройство относится к другому физическому диску;
#   2 — определить системный диск или сравнить устройства не удалось.
#
# Функция ничего не печатает как результат: вызывающая сторона анализирует
# именно код завершения.
is_system_device() {

    # Локальные переменные:
    # device        — проверяемое устройство;
    # data_partition — путь к разделу данных Home Assistant;
    # data_disk     — имя физического диска, содержащего раздел данных HA;
    # device_disk   — имя физического диска, содержащего выбранное устройство.
    local device="$1"
    local data_partition
    local data_disk
    local device_disk

    log_debug "is_system_device(): start"
    log_debug "Input device=${device}"

    # ----------------------------------------------------------
    # Найти раздел данных Home Assistant
    # ----------------------------------------------------------

    # Home Assistant OS предоставляет раздел данных через LABEL hassos-data.
    # Путь /dev/disk/by-label/... обычно является символической ссылкой udev.
    data_partition="/dev/disk/by-label/hassos-data"

    log_debug "Expected Home Assistant data symlink=${data_partition}"

    # -e проверяет существование пути с учётом разрешения символической ссылки.
    # Если ссылка или её целевой объект отсутствуют, определить системный диск нельзя.
    if [ ! -e "${data_partition}" ]; then
        log_debug "Home Assistant data symlink does not exist"
        return 2
    fi

    # Дополнительно проверяем, что путь указывает именно на блочное устройство.
    if [ ! -b "${data_partition}" ]; then
        log_debug "Home Assistant data path exists but is not a block device"
        log_debug "Path=${data_partition}"
        return 2
    fi

    log_debug "Home Assistant data symlink found"

    # readlink -f разрешает символические ссылки и возвращает конечный путь.
    # stderr скрывается; `|| true` позволяет обработать неудачу проверкой ниже.
    data_partition="$(readlink -f "${data_partition}" 2>/dev/null || true)"

    # Пустой результат означает, что фактический путь раздела получить не удалось.
    if [ -z "${data_partition}" ]; then
        log_debug "Failed to resolve Home Assistant data symlink"
        return 2
    fi

    log_debug "Resolved Home Assistant data partition=${data_partition}"

    # ----------------------------------------------------------
    # Определить физический диск, содержащий раздел Home Assistant
    # ----------------------------------------------------------

    # lsblk -no PKNAME возвращает имя родительского блочного устройства.
    # Для раздела это обычно имя диска, например sda для sda8.
    # -n отключает заголовок, -o PKNAME выбирает только нужное поле.
    data_disk="$(lsblk -no PKNAME "${data_partition}" 2>/dev/null || true)"

    log_debug "Home Assistant data PKNAME=${data_disk:-none}"

    # Если родительский диск определить не удалось, результат проверки неизвестен.
    if [ -z "${data_disk}" ]; then
        log_debug "Unable to determine Home Assistant data disk"
        return 2
    fi

    log_debug "Home Assistant physical disk=${data_disk}"

    # ----------------------------------------------------------
    # Определить физический диск выбранного устройства
    # ----------------------------------------------------------

    # Аналогично определяем родительский диск для устройства, выбранного пользователем.
    device_disk="$(lsblk -no PKNAME "${device}" 2>/dev/null || true)"

    log_debug "Selected device PKNAME=${device_disk:-none}"

    # У целого диска нет родительского диска, поэтому PKNAME будет пустым.
    # В таком случае рассматриваем само выбранное устройство как возможный целый диск.
    if [ -z "${device_disk}" ]; then

        log_debug "PKNAME empty, assuming selected device may be a whole disk"

        # readlink -f разрешает ссылку устройства, basename оставляет только
        # последний компонент пути.
        # Например, /dev/disk/by-id/... может превратиться в имя вроде sdb.
        device_disk="$(basename "$(readlink -f "${device}" 2>/dev/null || true)")"

        log_debug "Resolved selected device basename=${device_disk:-none}"
    fi

    # Если имя диска всё ещё пустое, сравнение выполнить невозможно.
    if [ -z "${device_disk}" ]; then
        log_debug "Unable to determine selected device disk"
        return 2
    fi

    log_debug "Home Assistant data disk=${data_disk}"
    log_debug "Selected device disk=${device_disk}"

    # ----------------------------------------------------------
    # Сравнить физические диски
    # ----------------------------------------------------------

    # Сравниваем имена родительских дисков.
    # Совпадение означает, что выбранное устройство находится на том же диске,
    # где размещён раздел данных Home Assistant.
    if [ "${device_disk}" = "${data_disk}" ]; then
        log_debug "Selected device belongs to Home Assistant data disk"
        log_debug "is_system_device(): result=SYSTEM"
        return 0
    fi

    # Имена различаются — выбранное устройство относится к другому диску.
    log_debug "Selected device does not belong to Home Assistant data disk"
    log_debug "is_system_device(): result=NOT_SYSTEM"

    return 1
}


# ------------------------------------------------------------------
# Проверка выбранного устройства хранения
# ------------------------------------------------------------------

# check_storage() выполняет предварительную проверку настроенного DEVICE:
# 1. проверяет, что параметр задан;
# 2. разрешает его в блочное устройство;
# 3. исключает физический диск Home Assistant;
# 4. проверяет наличие распознаваемой файловой системы.
#
# Использует глобальную переменную DEVICE и функцию emit() для отправки
# события storage_failed при отдельных сценариях отказа.
#
# Возвращает 0 при успешной проверке и 1 при отказе.
check_storage() {

    # Локальные результаты и временные значения:
    # device       — разрешённый путь к блочному устройству;
    # system_check — код возврата is_system_device();
    # fstype       — тип файловой системы, определённый lsblk.
    local device
    local system_check
    local fstype

    log_debug "check_storage(): start"
    log_debug "Configured DEVICE=${DEVICE:-none}"

    # Сообщаем в журнале, что начинается проверка подключаемого устройства.
    bashio::log.cyan "Connecting to configured device..."

    # ----------------------------------------------------------
    # Проверить наличие настройки DEVICE
    # ----------------------------------------------------------

    if [ -z "${DEVICE}" ]; then
        bashio::log.red "No device configured"

        # Отправляем событие о неудачной проверке.
        # reason задаёт общую категорию отказа, error — конкретную причину.
        emit storage_failed \
            '{"reason":"device_error", "error":"no_device_configured"}'

        return 1
    fi

    # ----------------------------------------------------------
    # Преобразовать DEVICE в путь к блочному устройству
    # ----------------------------------------------------------

    # Вызываем resolve_device и сохраняем напечатанный ею путь.
    # `|| { ...; }` задаёт отдельную ветку на случай ненулевого кода возврата.
    device="$(resolve_device "${DEVICE}")" || {
        bashio::log.red \
            "Device ${DEVICE} not found or not a block device"

        emit storage_failed \
            '{"reason":"device_error", "error":"not_block_device"}'

        return 1
    }

    log_debug "Resolved device=${device}"

    # ----------------------------------------------------------
    # Проверить, не является ли устройство системным диском HA
    # ----------------------------------------------------------

    log_debug "Running system device check for ${device}"

    # Выполняем проверку принадлежности системному диску.
    # Следующей командой сохраняем её код возврата в system_check.
    is_system_device "${device}"
    system_check=$?

    log_debug "is_system_device() returned code=${system_check}"

    # Разбираем три документированных результата is_system_device():
    # 0 — системный диск: использование запрещается;
    # 1 — другой диск: проверка безопасности пройдена;
    # 2 — системный диск определить не удалось: продолжать нельзя;
    # остальные значения — неожиданный результат, также трактуем как отказ.
    case "${system_check}" in

        0)
            log_debug \
                "Selected device is part of Home Assistant data disk"

            bashio::log.red \
                "Home Assistant system disk cannot be used: ${device}"

            bashio::log.yellow \
                "Please select another disk for storage"

            emit storage_failed \
                '{"reason":"device_error", "error":"system_device_blocked"}'

            return 1
            ;;

        1)
            # Устройство находится не на системном диске Home Assistant.
            # Переходим к проверке файловой системы.
            log_debug "Selected device passed system disk check"
            ;;

        2)
            # Проверка не смогла надёжно определить системный диск.
            # В этой ветке работа прекращается, поскольку результат неизвестен.
            log_debug "System disk detection failed"

            bashio::log.red \
                "Unable to determine Home Assistant data disk"

            emit storage_failed \
                '{"reason":"device_error", "error":"system_device_check_failed"}'

            return 1
            ;;

        *)
            # Резервная ветка для любого кода, не предусмотренного контрактом функции.
            log_debug \
                "Unexpected return code from is_system_device(): ${system_check}"

            bashio::log.red \
                "Unable to determine Home Assistant data disk"

            emit storage_failed \
                '{"reason":"device_error", "error":"system_device_check_failed"}'

            return 1
            ;;
    esac

    # ----------------------------------------------------------
    # Определить тип файловой системы
    # ----------------------------------------------------------

    log_debug "Detecting filesystem via lsblk"

    # lsblk -no FSTYPE выводит тип файловой системы выбранного устройства.
    # stderr скрывается, а `|| true` позволяет обработать пустой результат
    # собственной проверкой ниже, не прерывая выполнение из-за set -e.
    fstype="$(lsblk -no FSTYPE "${device}" 2>/dev/null || true)"

    log_debug "Detected fstype=${fstype:-none}"

    # Пустой тип означает, что файловая система не была обнаружена.
    if [ -z "${fstype}" ]; then
        bashio::log.red \
            "Filesystem not detected on ${device}"

        emit storage_failed \
            '{"reason":"device_error", "error":"no_filesystem"}'

        log_debug "check_storage(): failed reason=no_filesystem"
        return 1
    fi

    # Все предусмотренные предварительные проверки пройдены.
    log_debug "Filesystem validation passed"
    log_debug "Device=${device}"
    log_debug "Filesystem=${fstype}"

    bashio::log.green "Connection successful."

    log_debug "check_storage(): success"

    return 0
}


# ------------------------------------------------------------------
# Проверка точки монтирования и каталога назначения
# ------------------------------------------------------------------

# check_target() проверяет подготовленную целевую область хранения:
# 1. проверяет наличие имени целевого каталога;
# 2. повторно разрешает DEVICE;
# 3. формирует путь точки монтирования и путь каталога backups;
# 4. убеждается, что точка действительно смонтирована;
# 5. при необходимости создаёт каталог назначения;
# 6. проверяет возможность записи тестовым файлом.
#
# Использует глобальные переменные DEVICE, TARGET_ROOT и TARGET_DIR.
# Возвращает 0, если целевая область прошла проверки, иначе 1.
check_target() {

    log_debug "check_target(): start"

    # ----------------------------------------------------------
    # Проверка обязательного параметра целевого каталога
    # ----------------------------------------------------------

    # Без имени каталога невозможно сформировать конечный путь назначения.
    if [ -z "${TARGET_DIR}" ]; then
        bashio::log.red \
            "TARGET_DIR is empty (validation failure)"
        return 1
    fi

    # Повторно разрешаем DEVICE в системный путь.
    # В случае неудачи выводим сообщение и прекращаем проверку.
    local device
    device="$(resolve_device "${DEVICE}")" || {
        bashio::log.red \
            "Cannot resolve device in check_target"
        return 1
    }

    log_debug "Resolved device=${device}"

    # ----------------------------------------------------------
    # Сформировать пути точки монтирования и каталога назначения
    # ----------------------------------------------------------

    # basename оставляет последний компонент пути устройства.
    # Например, для /dev/sdb1 mount_name будет sdb1.
    local mount_name
    mount_name="$(basename "${device}")"

    # target — каталог, в который ожидается смонтировать устройство.
    # target_path — подкаталог TARGET_DIR внутри точки монтирования.
    local target="${TARGET_ROOT}/${mount_name}"
    local target_path="${target}/${TARGET_DIR}"

    log_debug "Mount target=${target}"
    log_debug "Target path=${target_path}"

    # ----------------------------------------------------------
    # Убедиться, что каталог является точкой монтирования
    # ----------------------------------------------------------

    # mountpoint -q проверяет, является ли указанный путь точкой монтирования.
    # Ключ -q отключает обычный вывод; результат определяется кодом возврата.
    # Инверсия ! переводит ненулевой результат проверки в условие входа в if.
    if ! mountpoint -q "${target}"; then
        bashio::log.red \
            "Target ${target} is not a mountpoint"
        return 1
    fi

    log_debug "Mountpoint verified"

    # ----------------------------------------------------------
    # Убедиться, что каталог назначения существует
    # ----------------------------------------------------------

    # -d проверяет наличие каталога.
    # Если его нет, создаём весь путь, включая отсутствующие родительские каталоги.
    if [ ! -d "${target_path}" ]; then
        bashio::log \
            "Target directory ${target_path} not found — creating"

        # mkdir -p создаёт каталог и необходимые родительские каталоги.
        # При ошибке выводим сообщение и прекращаем проверку.
        mkdir -p "${target_path}" || {
            bashio::log.red \
                "Failed to create target directory"
            return 1
        }

        log_debug "Target directory created"
    fi

    # ----------------------------------------------------------
    # Проверить возможность записи в целевой каталог
    # ----------------------------------------------------------

    # Имя временного тестового файла внутри каталога назначения.
    local testfile="${target_path}/.write_test"

    log_debug "Write test file=${testfile}"

    # touch создаёт пустой файл, если его нет, либо обновляет временные метки,
    # если файл с таким именем уже существует.
    # stderr скрывается, чтобы вместо системного сообщения вывести своё.
    if ! touch "${testfile}" 2>/dev/null; then
        bashio::log.red \
            "Target directory not writable"
        return 1
    fi

    # Удаляем тестовый файл после успешной проверки записи.
    rm -f "${testfile}"

    log_debug "Write test passed"

    bashio::log.green "Storage layer ready"
    log_debug "check_target(): success"

    return 0
}
