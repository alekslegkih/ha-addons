# os используется для работы с путями, проверки файлов и создания каталогов.
import os
# json читает options.json и сериализует итоговую runtime-конфигурацию.
import json
# sys предоставляет аргументы и коды завершения процесса.
import sys
# subprocess импортирован в исходнике; в текущей логике файла не вызывается.
import subprocess

# Подключаем проектный логгер для сообщений разного уровня важности.
from teletorrent.core.logger import get_logger
# Импортируем инициализацию языкового файла.
from teletorrent.core.loader import load_lang
# datetime и Path импортированы в исходнике; в текущей реализации ниже не используются.
from datetime import datetime
from pathlib import Path

# Создаём логгер, связанный с именем данного модуля.
logger = get_logger(__name__)


# ------------------------------------------------------------------------------
# Пути
# ------------------------------------------------------------------------------

# Входной конфиг от Home Assistant
# Файл с пользовательскими настройками аддона, предоставляемыми Home Assistant.
OPTIONS_FILE = "/data/options.json"

# Стандартный путь s6-overlay для env переменных
# Каждая переменная = отдельный файл
# Каталог s6-overlay: каждая переменная окружения представлена отдельным файлом.
ENV_DIR = "/run/s6/container_environment"

# Путь до языкового файла (его создаёт loader)
# Путь к пользовательскому языковому файлу, который создаёт/проверяет loader.
LANG_FILE = "/config/lang/message.lang"

# Путь для хранения offset Telegram (используется в runtime)
# Файл для сохранения offset Telegram между запусками приложения.
OFFSET_FILE = "/config/offset"


# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------

def fail(msg):
    # Унифицированная точка завершения при фатальной ошибке конфигурации:
    # сообщение выводится красным цветом, процесс завершается с кодом 1.
    # Фатальная ошибка - завершаем процесс с кодом 1
    logger.red(msg)
    sys.exit(1)


def write_env(name, value):
    # Записывает значение в отдельный файл каталога ENV_DIR.
    # name — имя переменной окружения, value — значение, которое будет приведено к строке.
    # Запись переменной окружения в s6 формате /run/s6/container_environment/<NAME>
    # - value = строка
    # Собираем полный путь к файлу конкретной переменной окружения.
    path = os.path.join(ENV_DIR, name)

    # Ошибки файловой системы перехватываются и переводятся в фатальную ошибку.
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(value))
    except Exception as e:
        fail(f"Failed to write env {name}: {e}")


# ------------------------------------------------------------------------------
# Читаем options.json
# ------------------------------------------------------------------------------

def load_options():
    # Проверяет наличие и загружает основной JSON-файл настроек аддона.
    # Читаем основной конфиг аддона.
    # Без options.json приложение не может получить обязательные параметры запуска.
    if not os.path.exists(OPTIONS_FILE):
        fail("options.json not found")

    # Читаем JSON из файла; ошибки открытия и разбора обрабатываются общим except.
    try:
        with open(OPTIONS_FILE) as f:
            return json.load(f)
    except Exception as e:
        fail(f"Failed to read options.json: {e}")


# ------------------------------------------------------------------------------
# Нормализуем: Telegram
# ------------------------------------------------------------------------------

def build_telegram(cfg):
    # Нормализует раздел Telegram из исходного options.json в формат runtime_cfg.
    # Подготавливаем Telegram конфиг для runtime.

    # Токен бота обязателен: без него Telegram-клиент не сможет авторизоваться.
    token = cfg.get("token")
    if not token:
        fail("config: 'token' is required")

    # Получаем исходный список пользователей; при отсутствии настройки используем [].
    raw_users = cfg.get("user_ids", [])

    # Сюда попадут только записи пользователей корректного формата и с числовым ID.
    users = []

    # Проверяем каждую запись отдельно, чтобы некорректная запись не останавливала весь цикл.
    for u in raw_users:
        # Запись должна быть словарём с полями u_id и, опционально, u_name.
        if not isinstance(u, dict):
            continue

        # Извлекаем идентификатор и отображаемое имя; если имя отсутствует,
        # используем строковое представление ID.
        uid = u.get("u_id")
        name = u.get("u_name", str(uid))

        # Приводим ID к целому числу для единообразного сравнения с Telegram user_id.
        try:
            uid = int(uid)
        except (TypeError, ValueError):
            continue

        # Сохраняем нормализованную запись пользователя в ожидаемом runtime-формате.
        users.append({
            "id": uid,
            "name": name
        })

    # Пустой список не считается фатальной ошибкой на этом этапе,
    # но приложение предупреждает, что авторизованных пользователей нет.
    if not users:
        logger.yellow("No authorized users configured")

    return {
        "token": token,
        "users": users
    }


# ------------------------------------------------------------------------------
# Нормализуем: Transmission
# ------------------------------------------------------------------------------

def build_transmission(cfg):
    # Формирует настройки подключения к Transmission RPC.
    # Подготавливаем конфиг для Transmission.

    # Если раздел transmission отсутствует, используем пустую конфигурацию.
    tcfg = cfg.get("transmission", {})

    # Адрес Transmission обязателен: без него невозможно построить RPC URL.
    host = tcfg.get("host")
    if not host:
        logger.red("Transmission is not configured: host is missing")
        raise SystemExit(1)

    # Порт RPC по умолчанию — 9091, если пользователь не задал другой.
    port = tcfg.get("port", 9091)

    # Формируем конечный URL
    # Собираем полный endpoint Transmission RPC из хоста и порта.
    url = f"http://{host}:{port}/transmission/rpc"

    # Учётные данные необязательны; ниже они будут включены в auth только парой.
    username = tcfg.get("username")
    password = tcfg.get("password")

    # Если нет авторизации — просто None
    # None означает, что HTTP Basic Auth не используется.
    auth = None
    # Авторизацию активируем только если заданы и имя пользователя, и пароль.
    if username and password:
        auth = [username, password]

    return {
        "url": url,
        "auth": auth
    }

# ------------------------------------------------------------------------------
# Нормализуем: Jellyfin
# ------------------------------------------------------------------------------

def build_jellyfin(cfg):
    # Нормализует параметры подключения к Jellyfin.
    # Подготавливаем конфиг для Jellyfin.

    # Отсутствующий раздел Jellyfin заменяется пустым словарём.
    jcfg = cfg.get("jellyfin", {})

    # Интеграция включена по умолчанию, если enabled явно не задан.
    enabled = jcfg.get("enabled", True)
    # Хост и порт используются для формирования базового URL Jellyfin.
    host = jcfg.get("host")
    port = jcfg.get("port", 8096)
    api_key = jcfg.get("api_key")

    # Если Jellyfin выключен — подключение не настраиваем.
    url = None
    # URL формируется только когда интеграция включена и указан host.
    if enabled and host:
        url = f"http://{host}:{port}"

    return {
        "enabled": enabled,
        "url": url,
        "api_key": api_key
    }

# ------------------------------------------------------------------------------
# Нормализуем: Proxy
# ------------------------------------------------------------------------------

def build_proxy(cfg):
    # Нормализует настройки прокси; при невалидных параметрах возвращает конфигурацию
    # с enabled=False, не останавливая запуск приложения.
    # Подготавливаем proxy конфиг.
    # - если disabled → игнорируем всё
    # - если enabled → собираем URL
    # - если что-то сломалось → отключаем proxy

    # Получаем настройки прокси или пустой словарь при отсутствии раздела.
    pcfg = cfg.get("proxy", {})

    # Прокси по умолчанию выключен.
    enabled = pcfg.get("enabled", False)

    # Если прокси выключен, остальные его параметры не анализируются.
    if not enabled:
        return {
            "enabled": False,
            "url": None
        }

    # Читаем тип прокси, адрес и порт для последующей валидации.
    ptype = pcfg.get("type")
    host = pcfg.get("host")
    port = pcfg.get("port")

    # проверка типа
    # Поддерживаются только два обозначенных типа: socks и http.
    if not ptype or ptype not in ("socks", "http"):
        logger.yellow("proxy enabled but invalid type → disabling")
        return {"enabled": False, "url": None}

    # проверка host/port
    # Для включённого прокси обязательны и хост, и порт.
    if not host or not port:
        logger.yellow("proxy enabled but host/port missing → disabling")
        return {"enabled": False, "url": None}

    # Для SOCKS используется socks5h (DNS-разрешение через прокси),
    # для HTTP-прокси — схема http.
    scheme = "socks5h" if ptype == "socks" else "http"

    username = pcfg.get("username")
    password = pcfg.get("password")

    # собираем URL
    # Если указана полная пара учётных данных, включаем её в URL прокси.
    if username and password:
        url = f"{scheme}://{username}:{password}@{host}:{port}"
    else:
        url = f"{scheme}://{host}:{port}"

    return {
        "enabled": True,
        "url": url
    }


# ------------------------------------------------------------------------------
# Main
# ------------------------------------------------------------------------------

def main():
    # Главная последовательность подготовки runtime-конфигурации и ENV.
    # Последовательность:
    # - читаем options.json
    # - нормализуем конфиг
    # - инициализируем lang (через loader)
    # - пишем ENV
    # - завершаемся

    logger.log("Config init started...")

    # ------------------------------------------------------------------
    # Загружаем конфиг
    # ------------------------------------------------------------------
    # Считываем исходные настройки Home Assistant из options.json.
    cfg = load_options()

    # ------------------------------------------------------------------
    # 2. Нормализуем (runtime-конфиг)
    # ------------------------------------------------------------------
    # Каждый раздел преобразуется своей функцией в ожидаемый клиентами формат.
    telegram = build_telegram(cfg)
    transmission = build_transmission(cfg)
    jellyfin = build_jellyfin(cfg)
    proxy = build_proxy(cfg)

    # Объединяем нормализованные настройки в единый объект для передачи runtime.
    runtime_cfg = {
        "telegram": telegram,
        "transmission": transmission,
        "jellyfin": jellyfin,
        "proxy": proxy
    }

    # ------------------------------------------------------------------
    # Инициализация языкового файла
    # ------------------------------------------------------------------
    # loader:
    # - создаёт файл если нет
    # - валидирует
    # - чиним если сломан
    # До запуска основных компонентов создаём/проверяем языковой файл.
    try:
        load_lang()
    except Exception as e:
        fail(f"Language init failed: {e}")

    # ------------------------------------------------------------------
    # Подготавливаем ENV директорию
    # ------------------------------------------------------------------
    # Создаём каталог s6 ENV, если его ещё нет; существующий каталог не вызывает ошибку.
    os.makedirs(ENV_DIR, exist_ok=True)

    # ------------------------------------------------------------------
    # Записываем переменные окружения
    # ------------------------------------------------------------------

    # Основной конфиг (единым JSON)
    # Передаём весь runtime-конфиг одной JSON-переменной окружения.
    write_env("TT_CONFIG_JSON", json.dumps(runtime_cfg))

    # Пути
    # Передаём путь к языковому файлу.
    write_env("TT_LANG_FILE", LANG_FILE)
    # Передаём путь к файлу offset Telegram.
    write_env("TT_OFFSET_FILE", OFFSET_FILE)

    logger.green("Config init completed successfully")

    # ------------------------------------------------------------------
    # Завершение
    # ------------------------------------------------------------------
    sys.exit(0)


# ------------------------------------------------------------------------------
# Entrypoint
# ------------------------------------------------------------------------------

if __name__ == "__main__":
    # При прямом запуске выполняем инициализацию конфигурации.
    main()
