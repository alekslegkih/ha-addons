#!/command/with-contenv bashio
# Скрипт выполняется внутри контейнерного окружения Home Assistant add-on.
# shellcheck shell=bash
# Указываем анализатору, что файл написан на Bash.

# Строгий режим Bash:
# -e          — завершать выполнение при ошибке команды с учётом контекста;
# -u          — считать неустановленные переменные ошибкой;
# -o pipefail — учитывать ошибки любой команды в конвейере.
set -euo pipefail


# ------------------------------------------------------------------
# Подключение выбранного устройства хранения
# ------------------------------------------------------------------

# mount_usb() выполняет полный сценарий подключения устройства:
# 1. разрешает DEVICE в путь блочного устройства;
# 2. проверяет тип устройства;
# 3. подготавливает каталог точки монтирования;
# 4. проверяет, не смонтировано ли устройство уже в этом каталоге;
# 5. если устройство уже смонтировано в другом месте — пробует bind mount;
# 6. определяет файловую систему;
# 7. выбирает способ прямого монтирования;
# 8. проверяет итоговое состояние точки монтирования.
#
# Использует глобальные DEVICE и TARGET_ROOT, функцию resolve_device()
# и функцию emit() для отправки событий о результате.
#
# Возвращает 0 при успешном подключении и 1 при отказе.
mount_usb() {

    log_debug "mount_usb(): start"
    log_debug "Requested DEVICE=${DEVICE}"
    log_debug "TARGET_ROOT=${TARGET_ROOT}"

    # ----------------------------------------------------------
    # Разрешить конфигурационное значение DEVICE
    # ----------------------------------------------------------

    # Локальная переменная для фактического системного пути устройства.
    local device

    # resolve_device() может найти устройство по прямому имени, LABEL или UUID.
    # Если функция завершилась с ошибкой, выполняется блок после ||.
    device="$(resolve_device "${DEVICE}")" || {
        bashio::log.red "Device ${DEVICE} not found"
        log_debug "resolve_device() failed"

        # Событие сообщает, что устройство по заданному значению не найдено.
        emit storage_failed '{"reason":"device_not_found"}'

        return 1
    }

    log_debug "Resolved device=${device}"

    # ----------------------------------------------------------
    # Дополнительная проверка типа устройства
    # ----------------------------------------------------------

    # Убеждаемся, что разрешённый путь является блочным устройством.
    if [ ! -b "${device}" ]; then
        bashio::log.red "Resolved path is not a block device: ${device}"

        # Дополнительная диагностика: показываем сведения ls -l о пути,
        # а если получить их не удалось — выводим текст not accessible.
        log_debug "ls -l ${device}: $(ls -l "${device}" 2>/dev/null || echo 'not accessible')"

        emit storage_failed '{"reason":"device_error", "error":"not_block_device"}'
        return 1
    fi

    # ----------------------------------------------------------
    # Подготовить каталог точки монтирования
    # ----------------------------------------------------------

    # basename получает последний компонент пути устройства.
    # Например, /dev/sdb1 превращается в sdb1.
    local mount_name
    mount_name="$(basename "${device}")"

    # Точка монтирования создаётся внутри TARGET_ROOT.
    # Например, при TARGET_ROOT=/mnt и mount_name=sdb1 путь будет /mnt/sdb1.
    local target="${TARGET_ROOT}/${mount_name}"

    log_debug "Mount name=${mount_name}"
    log_debug "Mount target=${target}"

    # mkdir -p создаёт каталог точки монтирования и отсутствующие родительские каталоги.
    # Если создать каталог не удалось, подключение прекращается.
    if ! mkdir -p "${target}"; then
        bashio::log.red "Cannot create ${target}"
        log_debug "mkdir failed with exit code=$?"
        emit storage_failed '{"reason":"device_error", "error":"mkdir_failed"}'
        return 1
    fi

    log_debug "Directory ensured: ${target}"

    # ----------------------------------------------------------
    # Проверить, не является ли target уже активной точкой монтирования
    # ----------------------------------------------------------

    # mountpoint -q проверяет сам факт монтирования по указанному пути.
    # Если target уже является точкой монтирования, функция не пытается
    # повторно подключать устройство к этому же каталогу.
    if mountpoint -q "${target}"; then
        bashio::log.red "Target ${target} is already a real mountpoint"

        # findmnt показывает сведения о существующем монтировании.
        # Если сведения получить не удалось, для диагностики используется unknown.
        log_debug "Existing mount: $(findmnt "${target}" || echo 'unknown')"

        emit storage_failed '{"reason":"device_error", "error":"already_mounted"}'
        return 1
    else
        log_debug "Target is not an active mountpoint"
    fi

    # ----------------------------------------------------------
    # Проверить, не смонтировано ли устройство в другом месте
    # (сценарий bind mount)
    # ----------------------------------------------------------

    # findmnt ищет точку монтирования, источником которой является device.
    # -n отключает заголовок, -o TARGET выводит только путь точки монтирования.
    # stderr скрывается; `|| true` позволяет обработать отсутствие результата.
    local src_mount
    src_mount="$(findmnt -n -o TARGET --source "${device}" 2>/dev/null || true)"

    # Непустой src_mount означает, что устройство уже доступно через другую точку.
    if [ -n "${src_mount}" ]; then
        log_debug "Device already mounted at ${src_mount}"
        log_debug "Attempting bind mount ${src_mount} -> ${target}"

        # Bind mount подключает уже существующее дерево каталогов
        # в другую точку файловой системы, не выполняя обычное монтирование
        # блочного устройства повторно.
        if mount --bind "${src_mount}" "${target}"; then
            bashio::log.green "Bind mount successful"
            log_debug "Bind mount exit code=$?"

            # Отправляем событие об успешном подключении через bind.
            emit storage_mounted '{"reason":"bind"}'
            return 0
        else
            bashio::log.red "Bind mount failed"
            log_debug "Bind mount exit code=$?"

            emit storage_failed '{"reason":"device_error", "error":"bind_failed"}'
            return 1
        fi
    else
        # Устройство не найдено среди уже смонтированных источников:
        # далее будет выполняться прямое монтирование блочного устройства.
        log_debug "Device is not mounted elsewhere (direct mount required)"
    fi

    # ----------------------------------------------------------
    # Определить тип файловой системы
    # ----------------------------------------------------------

    log_debug "Detecting filesystem type via blkid"

    # blkid -s TYPE запрашивает поле TYPE, а -o value выводит только его значение.
    # Например, результатом могут быть ntfs, exfat, vfat или ext4.
    # При отсутствии результата stderr скрывается, а `|| true` не даёт
    # ненулевому коду blkid прервать выполнение из-за set -e.
    local fstype
    fstype="$(blkid -o value -s TYPE "${device}" 2>/dev/null || true)"

    log_debug "blkid exit code=$?"
    log_debug "Detected filesystem='${fstype:-none}'"

    # Если тип файловой системы не определён, выбрать параметры mount нельзя.
    if [ -z "${fstype}" ]; then
        bashio::log.red "Filesystem type not detected"
        log_debug "blkid output empty for ${device}"

        emit storage_failed '{"reason":"device_error", "error":"unknown_fs"}'
        return 1
    fi

    # ----------------------------------------------------------
    # Выбрать стратегию прямого монтирования
    # ----------------------------------------------------------

    log_debug "Preparing mount strategy for fs=${fstype}"

    # ----------------------------------------------------------
    # Особая обработка NTFS: сначала драйвер ядра, затем ntfs-3g
    # ----------------------------------------------------------

    if [ "${fstype}" = "ntfs" ]; then
        log_debug "Filesystem is NTFS -> trying kernel ntfs first"

        # Первая попытка: использовать тип ntfs и заданные параметры доступа.
        # -t ntfs указывает тип файловой системы;
        # -o передаёт параметры монтирования:
        #   rw      — чтение и запись;
        #   uid=0   — владелец файлов root;
        #   gid=0   — группа root;
        #   umask=022 — маска прав для создаваемых объектов.
        if mount -t ntfs -o rw,uid=0,gid=0,umask=022 "$device" "$target"; then
            log_debug "Mounted using kernel ntfs driver"
        else
            # Сохраняем код завершения команды в локальную переменную
            # для диагностического сообщения о первой попытке.
            local first_exit=$?
            log_debug "Kernel ntfs mount failed with code=${first_exit}"
            log_debug "Trying fallback to ntfs-3g"

            # Вторая попытка использует драйвер ntfs-3g.
            # Набор параметров доступа сохраняется таким же, как в первой попытке.
            if mount -t ntfs-3g -o rw,uid=0,gid=0,umask=022 "$device" "$target"; then
                log_debug "Mounted using ntfs-3g fallback"
            else
                # Код завершения второй попытки сохраняется для debug-журнала.
                local second_exit=$?
                log_debug "ntfs-3g mount failed with code=${second_exit}"

                # Обе стратегии NTFS не привели к успешному монтированию.
                bashio::log.red "Direct mount failed (ntfs + ntfs-3g)"
                emit storage_failed "{\"reason\":\"device_error\",  \"error\":\"fs=ntfs\"}"
                return 1
            fi
        fi

    # ----------------------------------------------------------
    # Все остальные типы файловых систем
    # ----------------------------------------------------------

    else
        # Массив Bash для аргументов команды mount.
        # Использование массива сохраняет границы аргументов и позволяет
        # передать их команде как отдельные элементы через "${mount_args[@]}".
        local mount_args=()

        # В зависимости от типа файловой системы формируем собственный набор аргументов.
        case "${fstype}" in
            exfat)
                log_debug "Filesystem is exFAT"

                # Для exFAT задаём тип, режим чтения/записи и параметры владельца/маски.
                mount_args=(-t exfat -o rw,uid=0,gid=0,umask=022 "$device" "$target")
                ;;

            vfat|fat|fat32)
                log_debug "Filesystem is FAT"

                # Варианты обозначения FAT направляются на драйвер типа vfat.
                # Параметры доступа аналогичны ветке exFAT.
                mount_args=(-t vfat -o rw,uid=0,gid=0,umask=022 "$device" "$target")
                ;;

            *)
                log_debug "Filesystem is ${fstype} -> generic mount"

                # Для всех остальных типов используется обобщённая форма:
                # передаём обнаруженный тип файловой системы, устройство и точку монтирования.
                mount_args=(-t "$fstype" "$device" "$target")
                ;;
        esac

        # Показываем подготовленный набор аргументов в диагностическом журнале.
        log_debug "Executing mount with args: ${mount_args[*]}"

        # Выполняем прямое монтирование с выбранным набором аргументов.
        # При неуспехе выполняется блок обработки отказа.
        if ! mount "${mount_args[@]}"; then
            # Переменная используется для записи кода завершения в диагностический журнал.
            local exit_code=$?
            bashio::log.red "Direct mount failed"
            log_debug "Mount failed with exit code=${exit_code}"

            # Дополнительная диагностика ядра: последние 10 строк dmesg.
            # Это может дать сведения о причине отказа драйвера или устройства.
            log_debug "Kernel dmesg (last 10 lines):"
            log_debug "$(dmesg | tail -n 10)"

            # В событии фиксируется тип файловой системы, на которой произошёл отказ.
            emit storage_failed "{\"reason\":\"device_error\", \"error\":\"fs=${fstype}\"}"
            return 1
        fi
    fi

    # ----------------------------------------------------------
    # Финальная проверка результата монтирования
    # ----------------------------------------------------------

    # Независимо от выбранной стратегии ещё раз проверяем,
    # что target действительно стал точкой монтирования.
    if mountpoint -q "${target}"; then
        log_debug "Final verification successful: ${target} is a mountpoint"

        # findmnt выводит сведения о фактическом монтировании для диагностики.
        log_debug "findmnt result:"
        log_debug "$(findmnt "${target}")"

        # Здесь ранее/при разработке предусмотрена отправка события storage_mounted
        # с причиной direct и типом файловой системы, но строка сейчас закомментирована.
        # emit storage_mounted "{\"reason\":\"direct\",\"fs\":\"${fstype}\"}"
        return 0
    else
        # Команда mount могла завершиться без явной ошибки, но итоговая проверка
        # не подтвердила наличие точки монтирования.
        bashio::log.red "Mount command succeeded but mountpoint check failed"

        log_debug "findmnt output:"
        log_debug "$(findmnt "${target}" || echo 'not found')"

        emit storage_failed "{\"reason\":\"device_error\", \"error\":\"fs=${fstype}\"}"

        return 1
    fi
}
