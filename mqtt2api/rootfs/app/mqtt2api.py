"""
MQTT -> HTTP API / WebSocket шлюз для Home Assistant Add-on.

Назначение:
  * получать MQTT-сообщения от устройств;
  * хранить последнее состояние каждого устройства в памяти процесса;
  * отдавать состояние через GET /api/state;
  * публиковать команды через POST /api/command;
  * транслировать события подключённым WebSocket-клиентам.

Важно: это комментарии к существующей реализации. Логика программы намеренно
не менялась. Состояние devices хранится только в оперативной памяти и теряется
при перезапуске процесса.
"""

# asyncio — асинхронный цикл событий: позволяет одновременно обслуживать HTTP,
# WebSocket и MQTT без отдельного потока на каждую операцию.
import asyncio

# json — чтение конфигурации и MQTT JSON payload, а также формирование HTTP-ответов.
import json

# logging — журналирование ошибок, подключений и диагностических сообщений.
import logging

# os — чтение переменных окружения, в частности токена Supervisor.
import os

# ssl — настройка TLS для HTTPS-сервера.
import ssl

# sys — вывод логов в stdout и завершение процесса с кодом ошибки.
import sys

# Path — удобная и кроссплатформенная проверка файлов конфигурации и сертификатов.
from pathlib import Path

# aiohttp — асинхронный HTTP-клиент (для запроса к Supervisor) и HTTP-сервер.
import aiohttp
from aiohttp import web, WSMsgType

# Client — MQTT-клиент; MqttError — базовая ошибка MQTT-библиотеки.
from aiomqtt import Client, MqttError


# -----------------------------------------------------------------------------
# 1. КОНСТАНТЫ И НАСТРОЙКИ ПО УМОЛЧАНИЮ
# -----------------------------------------------------------------------------

# Файл с пользовательскими параметрами Home Assistant Add-on.
# Ожидается JSON с api_secret, modules и необязательными TLS/log параметрами.
OPTIONS_PATH = Path("/data/options.json")

# Внутренний API Home Assistant Supervisor, через который аддон получает
# реквизиты MQTT-сервиса (адрес, порт, имя пользователя и пароль).
MQTT_SERVICE_URL = "http://supervisor/services/mqtt"

# 0.0.0.0 означает слушать на всех сетевых интерфейсах контейнера.
# Это не адрес для подключения клиента; это адрес привязки сервера.
HTTP_HOST = "0.0.0.0"

# TCP-порт HTTPS API.
HTTP_PORT = 52341

# Разрешённые окончания MQTT-топиков. Ожидаемый формат топика:
# module/device_id/data, module/device_id/state или module/device_id/warnings.
SUFFIXES = ("data", "state", "warnings")

# Именованный логгер — все сообщения этого модуля будут иметь имя mqtt2api.
log = logging.getLogger("mqtt2api")


# -----------------------------------------------------------------------------
# 2. ЗАГРУЗКА И ПРОВЕРКА КОНФИГУРАЦИИ ADD-ON
# -----------------------------------------------------------------------------

def load_options():
    """Прочитать /data/options.json, проверить параметры и вернуть словарь CFG.

    Возвращаемые ключи:
      api_secret — секрет для Bearer-аутентификации HTTP/WebSocket;
      modules    — список разрешённых имён модулей MQTT;
      certfile   — путь к TLS-сертификату;
      keyfile    — путь к закрытому TLS-ключу;
      log_level  — уровень логирования.

    При любой критичной ошибке выбрасывается RuntimeError: приложение не должно
    запускаться с неполной или некорректной конфигурацией.
    """
    # Проверяем наличие файла отдельно, чтобы сообщить понятную причину.
    if not OPTIONS_PATH.exists():
        raise RuntimeError(f"Options file not found: {OPTIONS_PATH}")

    # Читаем файл как текст и преобразуем JSON в Python-объект (обычно dict).
    try:
        raw = json.loads(OPTIONS_PATH.read_text())
    except json.JSONDecodeError as exc:
        # from exc сохраняет исходную ошибку как причину (exception chaining).
        raise RuntimeError(f"Invalid JSON in {OPTIONS_PATH}: {exc}") from exc

    # Секрет обязателен. Пустая строка, null или отсутствующий ключ превращаются
    # в "" из-за конструкции `or ""`.
    api_secret = raw.get("api_secret") or ""
    if not api_secret:
        raise RuntimeError("api_secret is empty, set it in addon options")

    # modules — белый список модулей, для которых разрешена обработка MQTT.
    # `or []` также превращает отсутствующее/пустое значение в пустой список.
    modules = raw.get("modules") or []
    if not isinstance(modules, list) or not modules:
        raise RuntimeError(
            "modules is empty, fill at least one module in addon options"
        )

    # Проверяем каждый элемент списка.
    # Имя должно быть строкой и не должно содержать MQTT wildcard-символы
    # (+ и #) или разделитель уровней топика (/). Так один module — один уровень.
    for module in modules:
        if not isinstance(module, str) or not module or "/" in module \
                or "+" in module or "#" in module:
            raise RuntimeError(f"Invalid module name: {module!r}")

    # Сертификат и ключ можно переопределить в options.json.
    # Если значения отсутствуют или пусты — используются пути Home Assistant.
    certfile = raw.get("certfile") or "/ssl/fullchain.pem"
    keyfile = raw.get("keyfile") or "/ssl/privkey.pem"

    # Проверяем существование обоих файлов и то, что это именно файлы.
    # Здесь ещё не проверяется, что сертификат и ключ образуют пару; это
    # окончательно проверит ssl_context.load_cert_chain() при старте сервера.
    for path in (certfile, keyfile):
        if not Path(path).is_file():
            raise RuntimeError(f"TLS file not found: {path}")

    # Уровень по умолчанию WARNING. upper() позволяет указать warning, Warning и т.п.
    log_level = (raw.get("log_level") or "warning").upper()

    # Поддерживаются только четыре перечисленных уровня.
    if log_level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise RuntimeError(f"Invalid log_level: {log_level!r}")

    # Возвращаем нормализованную конфигурацию. В дальнейшем CFG ссылается на неё.
    return {
        "api_secret": api_secret,
        "modules": modules,
        "certfile": certfile,
        "keyfile": keyfile,
        "log_level": log_level,
    }


# -----------------------------------------------------------------------------
# 3. НАСТРОЙКА ЖУРНАЛИРОВАНИЯ
# -----------------------------------------------------------------------------

def setup_logging(level_name):
    """Настроить общий logging.

    level_name — строка DEBUG/INFO/WARNING/ERROR, уже проверенная load_options().
    getattr(logging, level_name) преобразует имя уровня в числовую константу.
    """
    logging.basicConfig(
        level=getattr(logging, level_name),
        # Время, уровень и текст события — удобно для просмотра логов аддона.
        format="%(asctime)s %(levelname)s %(message)s",
        # stdout обычно подхватывается системой логирования Home Assistant.
        stream=sys.stdout,
    )


# -----------------------------------------------------------------------------
# 4. ПОЛУЧЕНИЕ УЧЁТНЫХ ДАННЫХ MQTT ОТ SUPERVISOR
# -----------------------------------------------------------------------------

async def fetch_mqtt_credentials():
    """Асинхронно запросить параметры MQTT у Home Assistant Supervisor.

    Возвращает dict с host, port, username, password.
    Нужен SUPERVISOR_TOKEN в переменных окружения контейнера.
    """
    # Supervisor token — служебный токен аддона. Не путать его с api_secret:
    # SUPERVISOR_TOKEN нужен самому аддону для обращения к Supervisor,
    # api_secret нужен внешним клиентам для доступа к этому HTTP API.
    token = os.environ.get("SUPERVISOR_TOKEN")
    if not token:
        raise RuntimeError("SUPERVISOR_TOKEN is not set")

    # Supervisor ожидает Bearer-токен в HTTP-заголовке Authorization.
    headers = {"Authorization": f"Bearer {token}"}
    try:
        # ClientSession управляет HTTP-соединениями; async with гарантирует закрытие.
        async with aiohttp.ClientSession() as session:
            # GET к API Supervisor. timeout=10 ограничивает общее время ожидания
            # ответа десятью секундами, чтобы запуск не завис навсегда.
            async with session.get(
                MQTT_SERVICE_URL, headers=headers,
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                # Принимается только HTTP 200. Любой другой статус считается ошибкой.
                if resp.status != 200:
                    raise RuntimeError(
                        f"Supervisor MQTT API returned {resp.status}"
                    )
                # Асинхронно читаем тело ответа и разбираем JSON.
                body = await resp.json()
    except aiohttp.ClientError as exc:
        # Сюда попадают сетевые ошибки aiohttp: DNS, соединение, таймаут и т.п.
        raise RuntimeError(f"Cannot reach Supervisor MQTT API: {exc}") from exc

    # Supervisor должен вернуть объект с полем result равным "ok".
    if not isinstance(body, dict) or body.get("result") != "ok":
        raise RuntimeError(f"Supervisor MQTT API error: {body}")

    # Поле data должно быть объектом, содержащим реквизиты MQTT.
    data = body.get("data")
    if not isinstance(data, dict):
        raise RuntimeError(f"Supervisor MQTT API returned no data: {body}")

    # Извлекаем обязательные параметры подключения.
    host = data.get("host")
    port = data.get("port")
    username = data.get("username")
    password = data.get("password")

    # Все четыре параметра обязательны. Проверка `not` отсекает также пустые
    # строки, None и числовой ноль. Порт затем приводится к int.
    if not host or not port or not username or not password:
        raise RuntimeError(f"Incomplete MQTT credentials from Supervisor: {data}")

    return {
        "host": host,
        "port": int(port),  # aiomqtt ожидает числовой порт.
        "username": username,
        "password": password,
    }


# -----------------------------------------------------------------------------
# 5. ОБЩЕЕ СОСТОЯНИЕ ПРОЦЕССА
# -----------------------------------------------------------------------------

# CFG — конфигурация из options.json. Заполняется в main() до запуска сервера.
CFG = None

# MQTT_CFG — параметры MQTT от Supervisor. Также заполняется в main().
MQTT_CFG = None

# Кэш устройств в оперативной памяти.
# Ключ: "module/device_id"; значение: словарь с последними известными данными.
# Это НЕ постоянное хранилище: после рестарта данные будут получены заново из MQTT.
devices = {}

# Множество активных WebSocket-соединений. set удобен тем, что соединение можно
# добавить при подключении и удалить при отключении; дубликатов в нём не бывает.
websockets = set()

# Текущий MQTT-клиент. None означает, что клиент сейчас не подключён/не доступен.
mqtt_client = None

# Флаг состояния MQTT-соединения. Используется в ответах API и WebSocket-событиях.
mqtt_connected = False


# -----------------------------------------------------------------------------
# 6. АУТЕНТИФИКАЦИЯ И ПРОВЕРКА ИДЕНТИФИКАТОРОВ
# -----------------------------------------------------------------------------

def authorized(request):
    """Проверить Bearer-секрет в HTTP-заголовке Authorization.

    Ожидаемый заголовок: Authorization: Bearer <api_secret>.
    Сравнение строгое: пробелы, регистр и само значение должны совпасть.
    """
    return request.headers.get("Authorization", "") == (
        "Bearer " + CFG["api_secret"]
    )


def require_auth(request):
    """Обязательная проверка доступа; при неудаче прерывает обработчик HTTP 401."""
    if not authorized(request):
        # Исключение aiohttp прекращает дальнейшее выполнение обработчика.
        raise web.HTTPUnauthorized(
            text='{"error":"unauthorized"}',
            content_type="application/json",
        )


def valid_identifier(value):
    """Проверить один сегмент MQTT-топика (module или device_id).

    Разрешается непустая строка без '/', '+', '#', '.' и '..'.
    Запрет wildcard-символов не позволяет подставлять шаблоны MQTT вместо имени.
    Запрет '/' гарантирует, что идентификатор не создаст дополнительные уровни.
    """
    return (
        isinstance(value, str)
        and bool(value)
        and value not in (".", "..")
        and "/" not in value
        and "+" not in value
        and "#" not in value
    )


def module_enabled(module):
    """Проверить, включён ли модуль в белом списке CFG['modules']."""
    return module in CFG["modules"]


def get_device_from_request(request):
    """Извлечь module/device_id из query string и проверить их.

    Пример URL: /api/state?module=climate&device_id=room1
    Возвращает пару (module, device_id).

    HTTP 400 — параметры отсутствуют или имеют недопустимый формат.
    HTTP 403 — формат допустим, но module не разрешён настройкой modules.
    """
    # query.get(..., "") возвращает пустую строку, если параметр отсутствует.
    module = request.query.get("module", "")
    device_id = request.query.get("device_id", "")

    # Сначала проверяем синтаксис обоих идентификаторов.
    if not valid_identifier(module) or not valid_identifier(device_id):
        raise web.HTTPBadRequest(
            text='{"error":"invalid_device"}',
            content_type="application/json",
        )

    # Затем проверяем разрешение модуля — это отдельная проверка авторизации
    # на уровне ресурса, после общей проверки api_secret.
    if not module_enabled(module):
        raise web.HTTPForbidden(
            text='{"error":"module_not_enabled"}',
            content_type="application/json",
        )

    return module, device_id


def get_device(module, device_id):
    """Получить запись устройства или создать её при первом обращении.

    setdefault(key, default) возвращает существующую запись, если ключ уже есть;
    иначе помещает default в devices и возвращает его.
    """
    key = f"{module}/{device_id}"
    return devices.setdefault(key, {
        "module": module,
        "device_id": device_id,
        # Новое устройство наследует текущее общее состояние MQTT.
        "mqtt_connected": mqtt_connected,
        "device_state": None,       # Последнее сообщение из топика /state.
        "data": None,               # Последний разобранный JSON из /data.
        "last_data_received": None, # Момент получения /data по часам event loop.
    })


# -----------------------------------------------------------------------------
# 7. РАССЫЛКА СОБЫТИЙ ВСЕМ WEBSOCKET-КЛИЕНТАМ
# -----------------------------------------------------------------------------

async def broadcast(event):
    """Отправить один JSON event всем активным WebSocket-клиентам.

    Ошибочные/закрытые соединения сначала собираются в dead, а затем удаляются.
    Это безопаснее, чем менять множество websockets прямо во время обхода.
    """
    dead = []

    # list(websockets) создаёт снимок множества. Это защищает обход от изменения
    # исходного множества в процессе отправки/обработки соединений.
    for ws in list(websockets):
        try:
            await ws.send_json(event)
        except Exception:
            # Неудачная отправка обычно означает, что соединение уже закрыто
            # или стало недоступным. Остальным клиентам продолжаем рассылку.
            dead.append(ws)

    # Удаляем все соединения, которым не удалось доставить событие.
    for ws in dead:
        websockets.discard(ws)  # discard не вызывает ошибку, если элемента уже нет.


# -----------------------------------------------------------------------------
# 8. ФОНОВЫЙ MQTT WORKER: ПОДКЛЮЧЕНИЕ, ПОДПИСКА, ПРИЁМ СООБЩЕНИЙ
# -----------------------------------------------------------------------------

async def mqtt_worker(app):
    """Непрерывно поддерживать MQTT-подключение и обрабатывать входящие топики.

    app передаётся aiohttp lifecycle-механизмом. В текущей функции он напрямую
    не используется, но оставлен в сигнатуре для совместимости с lifecycle hook.

    Внешний while True обеспечивает повторные попытки подключения.
    """
    # Изменяем глобальные ссылки на клиент и флаг соединения.
    global mqtt_client, mqtt_connected

    while True:
        try:
            # async with открывает MQTT-соединение и гарантирует его закрытие
            # при выходе из блока, в том числе при исключении.
            async with Client(
                hostname=MQTT_CFG["host"],
                port=MQTT_CFG["port"],
                username=MQTT_CFG["username"],
                password=MQTT_CFG["password"],
            ) as client:
                # Сохраняем активный клиент: post_command() использует его для publish.
                mqtt_client = client
                mqtt_connected = True

                # Обновляем флаг во всех уже известных устройствах.
                for device in devices.values():
                    device["mqtt_connected"] = True

                log.info("Connected to MQTT at %s:%s", MQTT_CFG["host"], MQTT_CFG["port"])

                # Подписки используют два wildcard-уровня:
                # +/+/data означает: любой module / любой device_id / data.
                # QoS 1 — доставка как минимум один раз (возможны дубликаты).
                await client.subscribe("+/+/data", qos=1)
                await client.subscribe("+/+/state", qos=1)
                # Для предупреждений выбран QoS 0: доставка без подтверждения,
                # поэтому отдельные сообщения могут быть потеряны.
                await client.subscribe("+/+/warnings", qos=0)

                log.info("Subscribed to +/+/data, +/+/state, +/+/warnings")

                # Сообщаем всем WebSocket-клиентам, что MQTT подключён.
                await broadcast({
                    "type": "connection",
                    "mqtt_connected": True,
                })

                # Асинхронный итератор ждёт новые MQTT-сообщения, не блокируя HTTP.
                async for message in client.messages:
                    # Приводим Topic к строке и разбиваем на уровни по '/'.
                    topic = str(message.topic)
                    parts = topic.split("/")

                    # Принимается строго три уровня: module/device_id/suffix.
                    # Любой другой формат игнорируется.
                    if len(parts) != 3:
                        continue

                    module, device_id, suffix = parts

                    # Неизвестное окончание топика игнорируется.
                    if suffix not in SUFFIXES:
                        continue

                    # Хотя MQTT-подписка принимает любой module, фактически
                    # обрабатываются только модули из конфигурационного whitelist.
                    if not module_enabled(module):
                        continue

                    # MQTT payload приходит как bytes; декодируем его в UTF-8.
                    try:
                        payload = message.payload.decode("utf-8")
                    except UnicodeDecodeError:
                        # Невозможно интерпретировать сообщение как текст — пропускаем.
                        log.warning("Non-UTF-8 MQTT payload on %s", topic)
                        continue

                    # Получаем/создаём запись устройства в оперативном кэше.
                    device = get_device(module, device_id)

                    # Базовые поля события одинаковы для data/state/warning.
                    event = {
                        "module": module,
                        "device_id": device_id,
                    }

                    # ВЕТКА 1: топик заканчивается на /data.
                    if suffix == "data":
                        # Для data ожидается корректный JSON.
                        try:
                            data = json.loads(payload)
                        except json.JSONDecodeError:
                            # В отличие от warnings, некорректный JSON data
                            # не сохраняется даже как raw-текст: сообщение пропускается.
                            log.warning("Invalid JSON in %s", topic)
                            continue

                        # Перезаписываем кэш последними данными устройства.
                        device["data"] = data

                        # Сохраняем монотонное время получения, а не wall-clock.
                        # Оно подходит для вычисления возраста данных и не зависит
                        # от перевода системных часов/NTP.
                        device["last_data_received"] = (
                            asyncio.get_running_loop().time()
                        )

                        # Формируем WebSocket-событие для клиентов.
                        event.update(type="data", data=data)

                    # ВЕТКА 2: топик заканчивается на /state.
                    elif suffix == "state":
                        # State хранится как обычная строка; JSON здесь не требуется.
                        device["device_state"] = payload
                        event.update(type="state", state=payload)

                    # ВЕТКА 3: оставшийся разрешённый suffix — warnings.
                    else:
                        # Пытаемся трактовать предупреждение как JSON.
                        try:
                            warning = json.loads(payload)
                        except json.JSONDecodeError:
                            # Для warnings предусмотрен fallback: сохраняем исходный
                            # {"raw": payload}, чтобы не потерять предупреждение.
                            warning = {"raw": payload}
                        event.update(type="warning", warning=warning)

                    # После обработки любого корректного типа отправляем событие
                    # всем подключённым WebSocket-клиентам.
                    await broadcast(event)

        # Отмена asyncio-задачи — штатный сценарий при остановке приложения.
        # Исключение обязательно пробрасывается дальше, иначе shutdown зависнет
        # в цикле переподключения.
        except asyncio.CancelledError:
            raise
        except MqttError as exc:
            # Ошибка MQTT: записываем предупреждение, затем цикл попробует подключиться снова.
            log.warning("MQTT connection failed: %s", exc)
        except Exception:
            # Любая неожиданная ошибка логируется с traceback.
            # Worker не завершается окончательно — после finally будет повторная попытка.
            log.exception("Unexpected MQTT worker error")
        finally:
            # Этот блок выполняется и после штатного выхода из Client, и после ошибки.
            # Сбрасываем ссылку, чтобы HTTP-команда не использовала уже закрытый клиент.
            mqtt_client = None
            mqtt_connected = False

            # Отмечаем все устройства как отключённые.
            for device in devices.values():
                device["mqtt_connected"] = False

            # Уведомляем WebSocket-клиентов о потере MQTT-соединения.
            await broadcast({
                "type": "connection",
                "mqtt_connected": False,
            })

        # Пауза перед новой попыткой подключения — простая стратегия retry.
        # Фиксированные 3 секунды; экспоненциальной задержки здесь нет.
        await asyncio.sleep(3)


# -----------------------------------------------------------------------------
# 9. LIFECYCLE HOOKS: ЗАПУСК И ОСТАНОВКА MQTT WORKER
# -----------------------------------------------------------------------------

async def start_mqtt(app):
    """Хук aiohttp on_startup: запустить MQTT worker в фоне.

    create_task() запускает корутину параллельно с обслуживанием HTTP-сервера;
    функция не ждёт завершения бесконечного mqtt_worker.
    Ссылка на задачу сохраняется в app, чтобы её можно было отменить при остановке.
    """
    app["mqtt_task"] = asyncio.create_task(mqtt_worker(app))


async def stop_mqtt(app):
    """Хук aiohttp on_cleanup: корректно отменить и дождаться MQTT worker."""
    task = app.get("mqtt_task")
    if task:
        task.cancel()  # Посылает задаче CancelledError в ближайшей точке await.
        try:
            await task
        except asyncio.CancelledError:
            # Ожидаемая реакция на task.cancel(); не считаем её ошибкой.
            pass


# -----------------------------------------------------------------------------
# 10. HTTP GET /api/state — ПОЛУЧЕНИЕ СОСТОЯНИЯ УСТРОЙСТВА
# -----------------------------------------------------------------------------

async def get_state(request):
    """Вернуть последнее известное состояние устройства в JSON.

    Обязательные query-параметры:
      module    — имя модуля, которое есть в CFG['modules'];
      device_id — идентификатор устройства.

    Требуется заголовок Authorization: Bearer <api_secret>.
    """
    # Сначала проверяется общий секрет, затем параметры устройства.
    require_auth(request)
    module, device_id = get_device_from_request(request)

    # Если устройство ещё не публиковало сообщений, создаётся пустая запись.
    device = get_device(module, device_id)

    # Возраст данных пока неизвестен.
    age = None
    last = device["last_data_received"]
    if last is not None:
        # Разница между текущим monotonic time и временем последнего /data.
        # round(..., 1) округляет результат до десятых долей секунды.
        age = round(asyncio.get_running_loop().time() - last, 1)

    # Возвращаем последнее состояние из RAM. Это не запрос к устройству:
    # данные обновляются только тогда, когда MQTT worker получил сообщение.
    return web.json_response({
        "module": module,
        "device_id": device_id,
        "mqtt_connected": device["mqtt_connected"],
        "device_state": device["device_state"],
        "data": device["data"],
        "data_age_seconds": age,
    })


# -----------------------------------------------------------------------------
# 11. HTTP POST /api/command — ПУБЛИКАЦИЯ КОМАНДЫ В MQTT
# -----------------------------------------------------------------------------

async def post_command(request):
    """Проверить JSON-команду и опубликовать её в module/device_id/cmd.

    Query-параметры module и device_id задают адрес устройства.
    В JSON-теле обязательно поле command — непустая строка.
    В MQTT публикуется весь исходный JSON-объект, а не только command.
    """
    require_auth(request)
    module, device_id = get_device_from_request(request)

    # Нельзя отправить команду, если MQTT-клиент отсутствует или флаг соединения
    # ещё не установлен. Возвращаем HTTP 503 (сервис временно недоступен).
    if mqtt_client is None or not mqtt_connected:
        raise web.HTTPServiceUnavailable(
            text='{"error":"mqtt_disconnected"}',
            content_type="application/json",
        )

    # Читаем тело запроса как JSON.
    try:
        body = await request.json()
    except (json.JSONDecodeError, ValueError):
        # Невалидный JSON либо ошибка декодирования тела.
        raise web.HTTPBadRequest(
            text='{"error":"invalid_json"}',
            content_type="application/json",
        )

    # Верхний уровень должен быть объектом JSON, то есть Python dict.
    # Массив, строка, число, true и null не подходят.
    if not isinstance(body, dict):
        raise web.HTTPBadRequest(
            text='{"error":"expected_json_object"}',
            content_type="application/json",
        )

    # Проверяем обязательное поле command: тип str и непустое значение.
    # Остальные поля тела не валидируются и передаются дальше как есть.
    command = body.get("command")
    if not isinstance(command, str) or not command:
        raise web.HTTPBadRequest(
            text='{"error":"invalid_command"}',
            content_type="application/json",
        )

    # Формируем целевой топик команды.
    topic = f"{module}/{device_id}/cmd"

    try:
        await mqtt_client.publish(
            topic,
            # separators убирает пробелы после запятых/двоеточий — компактный JSON.
            json.dumps(body, separators=(",", ":")),
            qos=1,       # брокер подтверждает доставку на уровне MQTT QoS 1.
            retain=False # команда не сохраняется брокером как retained-сообщение.
        )
    except MqttError:
        # Ошибка публикации: логируем traceback и возвращаем HTTP 503.
        log.exception("MQTT command publish failed")
        raise web.HTTPServiceUnavailable(
            text='{"error":"publish_failed"}',
            content_type="application/json",
        )

    log.info("Published command %s to %s", command, topic)

    # Успешный ответ означает, что publish завершился без MqttError.
    # Это подтверждает публикацию брокеру, но не гарантирует, что само устройство
    # выполнило команду: подтверждение выполнения здесь не реализовано.
    return web.json_response({
        "published": True,
        "topic": topic,
        "command": command,
        "module": module,
        "device_id": device_id,
    })


# -----------------------------------------------------------------------------
# 12. WEBSOCKET /ws — СОБЫТИЯ В РЕАЛЬНОМ ВРЕМЕНИ
# -----------------------------------------------------------------------------

async def websocket_handler(request):
    """Открыть WebSocket, отправить начальный снимок и держать соединение.

    Клиент должен передать тот же Authorization: Bearer <api_secret>.
    Сервер отправляет initial при подключении, затем broadcast() рассылает события.
    Входящие сообщения от клиента не используются как команды.
    """
    require_auth(request)

    # heartbeat=30 включает периодические heartbeat-пакеты для обнаружения
    # зависших/оборванных соединений (интервал задаётся в секундах).
    ws = web.WebSocketResponse(heartbeat=30)
    await ws.prepare(request)  # Переводим HTTP-запрос в WebSocket-соединение.
    websockets.add(ws)         # Регистрируем соединение для последующих broadcast.

    # Сразу после подключения отдаём начальное состояние.
    # Это снимок текущего кэша, а не запрос свежих значений к MQTT-устройствам.
    await ws.send_json({
        "type": "initial",
        "mqtt_connected": mqtt_connected,
        "devices": list(devices.values()),
    })

    try:
        # Читаем входящий поток, чтобы обслуживать жизненный цикл соединения.
        # Содержимое обычных текстовых/бинарных сообщений здесь не обрабатывается.
        async for message in ws:
            if message.type == WSMsgType.ERROR:
                log.warning("WebSocket error: %s", ws.exception())
    finally:
        # Удаляем соединение при закрытии клиента или выходе из цикла.
        websockets.discard(ws)

    return ws


async def close_websockets(app):
    """Хук on_shutdown: закрыть все WebSocket-соединения при остановке сервера."""
    if websockets:
        # gather запускает закрытие всех соединений конкурентно.
        # return_exceptions=True не позволяет одной ошибке закрытия помешать остальным.
        await asyncio.gather(
            *(
                ws.close(code=1001, message=b"Server shutting down")
                for ws in list(websockets)
            ),
            return_exceptions=True,
        )


# -----------------------------------------------------------------------------
# 13. HEALTH CHECK — ПРОВЕРКА ДОСТУПНОСТИ HTTP-СЕРВЕРА
# -----------------------------------------------------------------------------

async def health(request):
    """Простой GET /health без проверки api_secret.

    Возвращает факт, что HTTP-приложение отвечает. Не проверяет MQTT,
    доступность устройств или корректность бизнес-логики.
    """
    return web.json_response({"service": "mqtt2api", "ok": True})


# -----------------------------------------------------------------------------
# 14. ТОЧКА ВХОДА: ПОДГОТОВКА И ЗАПУСК ПРИЛОЖЕНИЯ
# -----------------------------------------------------------------------------

def main():
    """Синхронная точка входа: конфигурация -> MQTT-реквизиты -> HTTPS-сервер."""
    # CFG и MQTT_CFG объявлены global, потому что присваиваем значения глобальным
    # переменным, которыми пользуются обработчики и mqtt_worker.
    global CFG, MQTT_CFG

    # ШАГ 1. Загружаем и валидируем локальные настройки аддона.
    try:
        CFG = load_options()
    except RuntimeError as exc:
        # До настройки основного логирования выводим только ошибки.
        logging.basicConfig(level=logging.ERROR, stream=sys.stdout)
        log.error("Configuration error: %s", exc)
        sys.exit(1)  # Код 1 означает аварийное завершение при старте.

    # ШАГ 2. Настраиваем логирование согласно конфигурации.
    setup_logging(CFG["log_level"])
    log.info("Options loaded: modules=%s log_level=%s",
             CFG["modules"], CFG["log_level"])

    # ШАГ 3. Получаем MQTT-реквизиты.
    # asyncio.run() создаёт event loop, выполняет корутину и закрывает loop.
    # Это допустимо здесь, потому что main() запускается до web.run_app().
    try:
        MQTT_CFG = asyncio.run(fetch_mqtt_credentials())
    except RuntimeError as exc:
        log.error("MQTT credentials error: %s", exc)
        sys.exit(1)

    log.info("MQTT credentials obtained: %s:%s",
             MQTT_CFG["host"], MQTT_CFG["port"])

    # ШАГ 4. Создаём aiohttp-приложение.
    # client_max_size ограничивает размер тела HTTP-запроса 64 KiB.
    app = web.Application(client_max_size=64 * 1024)

    # Регистрируем маршруты: метод HTTP + путь + функция-обработчик.
    app.router.add_get("/health", health)             # Проверка доступности.
    app.router.add_get("/api/state", get_state)       # Чтение кэша устройства.
    app.router.add_post("/api/command", post_command) # Публикация MQTT-команды.
    app.router.add_get("/ws", websocket_handler)      # WebSocket endpoint.

    # Lifecycle hooks aiohttp:
    # on_startup — запустить фоновый MQTT worker;
    # on_shutdown — закрыть WebSocket-клиентов;
    # on_cleanup — отменить и дождаться MQTT-задачи.
    app.on_startup.append(start_mqtt)
    app.on_shutdown.append(close_websockets)
    app.on_cleanup.append(stop_mqtt)

    # ШАГ 5. Создаём TLS-контекст для HTTPS.
    # CLIENT_AUTH — назначение контекста со стороны сервера; далее загружаем
    # сертификат сервера и закрытый ключ из настроек.
    ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    ssl_context.load_cert_chain(CFG["certfile"], CFG["keyfile"])

    # ШАГ 6. Запускаем HTTP-сервер с TLS, то есть клиенты используют https:// и wss://.
    # web.run_app блокирует main-поток до остановки сервера и управляет event loop.
    web.run_app(
        app,
        ssl_context=ssl_context,
        host=HTTP_HOST,
        port=HTTP_PORT,
        print=None,  # Отключаем стандартное сообщение aiohttp о запуске.
    )


# Этот блок выполняется только при непосредственном запуске файла:
# python mqtt2api_commented.py
# При импорте файла как модуля main() автоматически не вызывается.
if __name__ == "__main__":
    main()
