#!/command/with-contenv bashio
# shellcheck shell=bash

set -eEuo pipefail

# Пути к основным файлам и директориям
APP_DIR="/etc/apcupsd"
CONFIG_FILE="${APP_DIR}/apcupsd.conf"
TMP_FILE="${CONFIG_FILE}.tmp"

RUNTIME_DIR="/run/apcupsd"
LOG_DIR="/var/log/apcupsd"

# Файл для передачи параметров в longrun сервис
RUNTIME_CONFIG="${RUNTIME_DIR}/options.env"

# Информация об аддоне
ADDON_VERSION="$(bashio::app.version)"
ADDON_NAME="$(bashio::app.name)"

# Логирование
bashio::log "============================================="
bashio::log.blue "=== ${ADDON_NAME} ==="
bashio::log.blue "=== Version: ${ADDON_VERSION} ==="
bashio::log.green "Init started at: $(date '+%Y-%m-%d %H:%M:%S')"

# Проверка конфигурации
# Чтение и проверка параметров из options/schema

shutdown_host="$(bashio::config 'shutdown_host')"
use_usb="$(bashio::config 'use_usb')"

# Сетевые параметры читаем только в сетевом режиме.
# Сами настройки в options при USB-режиме не изменяются.
network_host=""
network_port=""

if [ "${use_usb}" = "false" ]; then
    network_host="$(bashio::config 'network.host')"
    network_port="$(bashio::config 'network.port')"

    if [ -z "${network_host//[[:space:]]/}" ]; then
        bashio::log.red "Network host is required when use_usb is false"
        exit 1
    fi

    # Дополнительная проверка порта на случай некорректной конфигурации.
    if ! [[ "${network_port}" =~ ^[0-9]+$ ]] \
        || [ "${network_port}" -lt 1 ] \
        || [ "${network_port}" -gt 65535 ]; then
        bashio::log.red "Invalid network port: ${network_port}"
        exit 1
    fi
fi

# Проверка уровня батареи (если задан)
if bashio::config.has_value 'shutdown_battery_level'; then
    shutdown_battery_level="$(bashio::config 'shutdown_battery_level')"

    # Проверяем, что значение — число в диапазоне 1..100
    if ! [[ "${shutdown_battery_level}" =~ ^[0-9]+$ ]] \
        || [ "${shutdown_battery_level}" -lt 1 ] \
        || [ "${shutdown_battery_level}" -gt 100 ]; then
        bashio::log.red "Invalid shutdown_battery_level: ${shutdown_battery_level}"
        exit 1
    fi
fi

# Проверка времени работы (если задано)
if bashio::config.has_value 'shutdown_runtime'; then
    shutdown_runtime="$(bashio::config 'shutdown_runtime')"

    # Проверяем диапазон 1..60 минут
    if ! [[ "${shutdown_runtime}" =~ ^[0-9]+$ ]] \
        || [ "${shutdown_runtime}" -lt 1 ] \
        || [ "${shutdown_runtime}" -gt 60 ]; then
        bashio::log.red "Invalid shutdown_runtime: ${shutdown_runtime}"
        exit 1
    fi
fi

# Подготовка директорий
bashio::log "Preparing runtime directories..."

mkdir -p "${RUNTIME_DIR}"
mkdir -p "${LOG_DIR}"

chmod 755 "${RUNTIME_DIR}"
chmod 755 "${LOG_DIR}"

# Генерация runtime конфигурации
# Передаём параметры в longrun-сервис
bashio::log "Writing runtime configuration..."

cat <<EOF > "${RUNTIME_CONFIG}"
SHUTDOWN_HOST=${shutdown_host}
USE_USB=${use_usb}
NETWORK_HOST=${network_host}
NETWORK_PORT=${network_port}
EOF

chmod 600 "${RUNTIME_CONFIG}"

# Генерация конфигурации apcupsd
# Полная генерация apcupsd.conf без использования старого файла
bashio::log "Generating apcupsd.conf..."

{
    # Заголовок обязателен (убирает warning apcupsd)
    echo "## apcupsd.conf v1.1 ##"

    # Базовая конфигурация
    # apcupsd одновременно получает данные от UPS и предоставляет локальный NIS.
    cat <<EOF
UPSNAME apc
NETSERVER on
NISIP 0.0.0.0
NISPORT 3551
EOF

    if [ "${use_usb}" = "true" ]; then
        cat <<EOF
UPSCABLE usb
UPSTYPE usb
DEVICE
EOF
    else
        cat <<EOF
UPSCABLE ether
UPSTYPE net
DEVICE ${network_host}:${network_port}
EOF
    fi

    # Опциональные параметры shutdown
    if bashio::config.has_value 'shutdown_battery_level'; then
        echo "BATTERYLEVEL ${shutdown_battery_level}"
    fi

    if bashio::config.has_value 'shutdown_runtime'; then
        echo "MINUTES ${shutdown_runtime}"
    fi

} > "${TMP_FILE}"

# Атомарная замена конфигурационного файла
mv "${TMP_FILE}" "${CONFIG_FILE}"
chmod 644 "${CONFIG_FILE}"

# Заглушаем стандартные скрипты apcupsd
for script in onbattery offbattery commfailure commok; do
    if [ -f "${APP_DIR}/${script}" ]; then
        cat <<'EOF' > "${APP_DIR}/${script}"
#!/bin/sh
exit 0
EOF
        chmod +x "${APP_DIR}/${script}"
    fi
done

bashio::log.yellow "Default apcupsd event scripts disabled"

bashio::log.green "Configuration generated successfully"

if [ "${use_usb}" = "true" ]; then
    bashio::log.green "UPS connection mode: USB"
else
    bashio::log.green "UPS connection mode: Network (${network_host}:${network_port})"
fi

if [ "${shutdown_host}" = "true" ]; then
    bashio::log "\033[0;34mShutdown host: \033[0;32menabled\033[0m"
else
    bashio::log "\033[0;34mShutdown host: \033[0;33mdisabled\033[0m"
fi

# Завершение
bashio::log.green "Init completed successfully"
