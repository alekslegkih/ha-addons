# time — задержки между повторными попытками RPC-запросов.
# base64 — кодирование содержимого .torrent в формат, который принимает Transmission RPC.
# re — извлечение BTIH-хеша из magnet-ссылки с помощью регулярного выражения.
# requests — HTTP-клиент для отправки запросов к Transmission RPC.
import time
import base64
import re
import requests

# Получаем общий логгер проекта; __name__ задаёт имя текущего модуля в логах.
from teletorrent.core.logger import get_logger

# Единый логгер используется для информационных сообщений и диагностики ошибок.
logger = get_logger(__name__)


# ------------------------------------------------------------------------------
# Internal state
# ------------------------------------------------------------------------------

# Глобальная HTTP-сессия requests. Создаётся в init() и повторно используется
# для всех RPC-вызовов, чтобы не создавать новое соединение на каждый запрос.
_session = None
# Адрес RPC endpoint Transmission, например http://localhost:9091/transmission/rpc.
_url = None
# Данные HTTP-аутентификации в формате tuple (логин, пароль) либо None,
# если аутентификация на стороне Transmission не настроена.
_auth = None

# Transmission использует специальный session id для защиты RPC-запросов от CSRF.
# При первом запросе сервер может вернуть новый идентификатор через HTTP 409.
# Transmission требует session id
# Текущий session id. До первого согласования с сервером равен None.
_session_id = None


# ------------------------------------------------------------------------------
# Инициализация
# ------------------------------------------------------------------------------
# Параметры:
#   config — общий словарь конфигурации приложения; ожидается секция config['transmission'].
#
# Назначение:
#   сохраняет адрес и учётные данные, создаёт HTTP-сессию и проверяет,
#   что Transmission доступен и отвечает на RPC-запрос session-get.
# Возвращаемое значение: явно ничего не возвращает; при проблеме возбуждает RuntimeError.
def init(config):
    # Инициализация клиента Transmission и проверка доступности RPC.

    # global разрешает изменять переменные уровня модуля, а не создавать локальные.
    # Эти значения затем используются всеми функциями клиента.
    global _session, _url, _auth, _session_id

    # Получаем настройки именно Transmission. Прямой доступ через [] означает,
    # что наличие секции 'transmission' обязательно: при её отсутствии возникнет KeyError.
    tcfg = config["transmission"]

    # Сохраняем RPC URL, который будет использоваться в каждом HTTP POST.
    _url = tcfg["url"]

    # auth необязателен: get() вернёт None, если параметр не задан.
    auth = tcfg.get("auth")
    # requests ожидает auth как tuple (username, password).
    # Если auth отсутствует или пустой, передаём None — без HTTP Basic Auth.
    _auth = tuple(auth) if auth else None

    # Создаём постоянную Session: она хранит настройки соединения и переиспользует
    # соединения между запросами.
    _session = requests.Session()
    # При новой инициализации сбрасываем старый session id.
    # Новый идентификатор будет согласован с сервером при первом RPC-вызове.
    _session_id = None

    logger.log(f"Transmission client initialized: {_url}")

    # Проверка выполняется сразу при запуске, чтобы недоступность Transmission
    # обнаружилась на этапе инициализации, а не при первой пользовательской операции.
    # Проверяем доступность Transmission через RPC.
    try:
        # session-get запрашивает параметры текущей сессии Transmission.
        # Здесь важен сам факт успешного RPC-ответа; данные сессии далее не используются.
        response = _rpc_call({
            "method": "session-get"
        })

        # Поле result должно содержать строку 'success'.
        # Если сервер вернул иной статус, считаем инициализацию неуспешной.
        if response.get("result") != "success":
            raise RuntimeError(
                f"Unexpected Transmission RPC response: {response}"
            )

        logger.log("Transmission connection verified")

    # Перехватываем любую ошибку проверки соединения: сетевую, HTTP, JSON
    # или неожиданную структуру ответа.
    except Exception as e:
        # Записываем исходную причину в журнал.
        logger.red(f"Transmission initialization failed: {e}")
        # Повторно возбуждаем RuntimeError с понятным сообщением для вызывающего кода.
        # Конструкция 'from e' сохраняет исходное исключение как причину (exception chaining).
        raise RuntimeError(
            f"Transmission is unavailable: {e}"
        ) from e


# ------------------------------------------------------------------------------
# Cлужба внутренних запросов
# ------------------------------------------------------------------------------
# Внутренняя функция, через которую проходят все RPC-операции этого клиента.
# Параметры:
#   payload — словарь RPC-запроса, обычно с ключами 'method' и 'arguments'.
#   timeout — максимальное время ожидания HTTP-ответа в секундах (по умолчанию 30).
# Возвращает JSON-ответ Transmission в виде Python-словаря.
# При HTTP/RPC-ошибке или неудачном согласовании session id возбуждает исключение.
def _rpc_call(payload, timeout=30):
    # Выполняет RPC запрос к Transmission.

    # Функция обновляет общий session id после ответа сервера HTTP 409.
    global _session_id

    # Заголовки формируются заново для текущего вызова.
    # Если session id уже известен, он будет добавлен ниже.
    headers = {}

        # Две попытки нужны для согласования session id:
        # первая может получить HTTP 409 и новый идентификатор, вторая повторяет запрос.
    for _ in range(2):  # максимум 2 попытки (обновление session_id)
        # Если идентификатор уже сохранён, отправляем его в заголовке.
        if _session_id:
            # Это обязательный для Transmission RPC заголовок после согласования с сервером.
            headers["X-Transmission-Session-Id"] = _session_id

        # Отправляем POST-запрос на RPC endpoint.
        # json=payload сериализует словарь в JSON-тело запроса.
        # auth=_auth включает настроенную HTTP-аутентификацию или отключает её.
        r = _session.post(
            _url,
            json=payload,
            headers=headers,
            auth=_auth,
            timeout=timeout
        )

        # HTTP 409 в протоколе Transmission означает, что session id отсутствует
        # или устарел. Сервер возвращает актуальный идентификатор в заголовке ответа.
        # Transmission требует session id
        # Отдельная ветка обработки 409: это ожидаемый шаг протокола, а не обычная ошибка.
        if r.status_code == 409:
            # Сохраняем выданный сервером session id для следующей попытки.
            _session_id = r.headers.get("X-Transmission-Session-Id")
            # Переходим к следующей итерации цикла и повторяем тот же payload.
            continue

        # Для остальных HTTP-статусов raise_for_status() возбуждает исключение
        # при ответе 4xx/5xx. При успешном статусе выполнение продолжается.
        r.raise_for_status()
        # Возвращаем разобранное JSON-тело ответа. Проверка RPC-поля result
        # выполняется вызывающими функциями там, где это необходимо.
        return r.json()

    # Если обе попытки закончились HTTP 409, корректный RPC-ответ не получен.
    # В этом случае явно сообщаем о неудаче согласования session id.
    raise RuntimeError("Transmission RPC failed (session negotiation)")


# ------------------------------------------------------------------------------
# Публичный API: список торрентов
# ------------------------------------------------------------------------------
# Публичная функция для получения списка торрентов из Transmission.
# Параметров не принимает.
# Возвращает список объектов торрентов; если ключи ответа отсутствуют, возвращает [].
def list_full():
    # Используется, в частности, после добавления торрента для проверки его наличия
    # и для чтения hashString, name, status и labels.
    # Получает список всех торрентов.
    # Используется для проверки действительно ли торрент добавился.

    # Формируем RPC-метод torrent-get и явно перечисляем нужные поля.
    # Запрос только выбранных полей уменьшает объём ответа сервера.
    payload = {
        # torrent-get — метод Transmission RPC для получения сведений о торрентах.
        "method": "torrent-get",
            # fields — список полей каждого торрента, которые нужно вернуть.
        "arguments": {
            "fields": ["hashString", "name", "status", "labels"]
        }
    }

    # Отправляем сформированный запрос через общий механизм RPC.
    data = _rpc_call(payload)

    # Извлекаем список torrents из arguments.
    # Цепочка get() защищает от отсутствующих ключей и даёт пустой список по умолчанию.
    return data.get("arguments", {}).get("torrents", [])

# ------------------------------------------------------------------------------
# Назначение и проверка метки Jellyfin
# ------------------------------------------------------------------------------
# Назначает торренту метку (label) и затем отдельно проверяет, что метка появилась.
# Параметры:
#   torrent_hash — хеш торрента в Transmission.
#   label — строковая метка, например jf_<ItemId>.
# Возвращает True, если метка найдена после повторного чтения; иначе False.
def _set_label(torrent_hash, label):
    # Назначает метку торренту и проверяет результат через torrent-get.

    # Без хеша нельзя однозначно определить торрент, а без метки нечего назначать.
    if not torrent_hash or not label:
        # Пишем причину отказа и завершаем функцию без RPC-запроса.
        logger.red("Cannot set Transmission label: hash or label is empty")
        return False

    # Логируем целевой торрент и метку для диагностики.
    logger.log(
        f"Setting Transmission label: hash={torrent_hash}, label={label}"
    )

    # torrent-set изменяет свойства уже существующего торрента.
    payload = {
            # ids указывает, к какому торренту применить изменение.
        "method": "torrent-set",
        "arguments": {
                # Передаём хеш в списке: RPC допускает набор идентификаторов.
            "ids": [torrent_hash],
                # labels — список меток, которые должны быть назначены торренту.
            "labels": [label]
        }
    }

        # Сначала выполняем команду изменения метки. Ответ RPC сам по себе
        # ещё не используется как окончательное подтверждение результата.
    try:
            # Отправляем отдельный запрос, чтобы назначение метки было изолировано
            # от операции добавления торрента.
        # Отправляем отдельный RPC-запрос на назначение метки.
        response = _rpc_call(payload)

            # В журнал попадает поле result, если оно есть; иначе — диагностическая строка.
        logger.log(
            f"Transmission label RPC response: "
            f"{response.get('result', 'no result field')}"
        )

            # Повторно читаем торренты с сервера: так проверяется фактическое состояние,
            # а не только факт получения ответа на torrent-set.
        # Повторно запрашиваем список торрентов вместе с метками.
        torrents = list_full()

            # Перебираем полученный список, чтобы найти нужный торрент по хешу.
        for torrent in torrents:
                # hashString — основной формат хеша в ответах Transmission.
            current_hash = torrent.get("hashString", "")

                # Сравнение без учёта регистра, поскольку hex-хеш может быть
                # представлен буквами верхнего или нижнего регистра.
            if current_hash.lower() != torrent_hash.lower():
                    # Чужие торренты пропускаем и продолжаем поиск.
                continue

                # Получаем фактический список меток найденного торрента.
            current_labels = torrent.get("labels", [])

                # Логируем результат чтения для диагностики расхождений.
            logger.log(
                f"Transmission labels after update: {current_labels}"
            )

                # Положительная ветка: ожидаемая метка присутствует в списке.
            if label in current_labels:
                    # Подтверждаем успешное назначение метки.
                logger.log(f"Transmission label confirmed: {label}")
                    # Возвращаем True и прекращаем поиск.
                return True

                # Отрицательная ветка: торрент найден, но требуемой метки нет.
            logger.red(
                f"Transmission label verification failed: "
                f"expected={label}, actual={current_labels}"
            )
                # Другие торренты проверять уже не нужно: хеш уникально определяет цель.
            return False

            # Если цикл завершился без совпадения, нужный торрент не найден.
        logger.red(
            f"Torrent not found during label verification: {torrent_hash}"
        )
        return False

        # Любая ошибка RPC или проверки метки приводит к False, а не выходит наружу.
    except Exception as e:
            # Сохраняем подробности ошибки в журнале.
        logger.red(f"Transmission label assignment failed: {e}")
        return False

# ------------------------------------------------------------------------------
# Публичный API: ДОбавляем torrent / magnet ссылку
# ------------------------------------------------------------------------------
# Добавляет в Transmission magnet-ссылку либо содержимое .torrent-файла.
# Параметры:
#   magnet — magnet URI; используется, если передан.
#   torrent_bytes — байты .torrent-файла; используются, если magnet не передан.
#   max_retries — число повторов сверх первой попытки (по умолчанию 2).
#   label — необязательная метка, например идентификатор медиатеки Jellyfin.
# Возвращает одну из строк: 'success', 'duplicate' или 'error'.
def add(magnet=None, torrent_bytes=None, max_retries=2, label=None):
    # Внутри функции выполняются добавление, проверка появления торрента
    # в списке Transmission и, при необходимости, назначение метки.
    # Добавляет torrent или magnet в Transmission.
    # Возвращает:
    # - success
    # - duplicate
    # - error

    # Проверяем, что передан хотя бы один способ добавления.
    # Если оба значения пустые/None, запрос не имеет полезных данных.
    if not magnet and not torrent_bytes:
        # ValueError сигнализирует вызывающему коду о неправильных аргументах.
        raise ValueError("magnet or torrent_bytes required")

    # Для magnet можно заранее извлечь BTIH-хеш: он пригодится, если
    # Transmission не вернёт хеш в ожидаемом поле ответа.
    # Определяем hash (для проверки magnet)
    # Изначально хеш неизвестен; для .torrent он будет получен из ответа RPC.
    torrent_hash = None

    # Извлекаем хеш только для magnet-ссылки.
    if magnet:
        # Ищем значение после btih:. Сейчас регулярное выражение допускает
        # только шестнадцатеричные символы; найденное значение нормализуем в lowercase.
        m = re.search(r"btih:([a-fA-F0-9]+)", magnet)
            # Если совпадение найдено, сохраняем первую группу регулярного выражения.
        if m:
            torrent_hash = m.group(1).lower()

    # Вложенная функция собирает RPC payload из уже выбранного типа входных данных.
    # Она вызывается на каждой попытке, чтобы формирование запроса было единообразным.
    # Собираем payload для Transmission RPC.
        # arguments содержит параметры конкретного RPC-метода.
    def build_payload():
        arguments = {}

            # Для magnet Transmission принимает URI в параметре filename.
        if magnet:
            arguments["filename"] = magnet
            # Иначе кодируем бинарное содержимое .torrent в Base64.
            # decode() преобразует полученные байты Base64 в строку для JSON.
        else:
            arguments["metainfo"] = base64.b64encode(
                torrent_bytes
            ).decode()

        # Возвращаем структуру запроса Transmission RPC.
        return {
            # torrent-add — RPC-метод добавления magnet или metainfo-файла.
            "method": "torrent-add",
            "arguments": arguments
        }

    # Основная попытка плюс max_retries дополнительных попыток.
    # Например, max_retries=2 означает максимум три прохода цикла.
    # Основной цикл retry
    for attempt in range(max_retries + 1):
        # Ошибки отдельной попытки обрабатываются ниже; при необходимости
        # цикл повторит запрос после паузы.
        try:
            # Диагностическое сообщение выводим только при первой попытке,
            # чтобы повторные проходы не дублировали сведения о входном объекте.
            if attempt == 0:
                # Для magnet логируем только первые 60 символов URI.
                # Это сокращает запись в журнале; полный URI может быть длинным.
                if magnet:
                    logger.log(f"Add magnet: {magnet[:60]}...")
                # Для файла логируем размер в байтах, а не бинарное содержимое.
                else:
                    logger.log(f"Add torrent file ({len(torrent_bytes)} bytes)")

            # Каждый раз строим payload для выбранного типа входных данных.
            payload = build_payload()

            # Выполняем torrent-add через общий RPC-слой.
            data = _rpc_call(payload)

            # В arguments Transmission возвращает сведения о добавленном торренте.
            result = data.get("arguments", {})

            # Здесь будет сохранён объект торрента из успешной или дублирующей ветки.
            torrent_info = None

            # Transmission использует разные ключи для нового торрента и дубликата.
            if "torrent-added" in result:
                # Ветка нового добавления: результат операции — success.
                status = "success"
                # Сохраняем данные торрента, возвращённые сервером.
                torrent_info = result["torrent-added"]
            # Если торрент уже присутствует, Transmission возвращает torrent-duplicate.
            elif "torrent-duplicate" in result:
                # Это не считается ошибкой: торрент уже есть на сервере.
                status = "duplicate"
                # Сохраняем сведения о существующем торренте для дальнейшей проверки.
                torrent_info = result["torrent-duplicate"]
                # Любая другая структура ответа не распознаётся этим клиентом.
                # Преобразуем её в исключение, чтобы сработала общая логика retry.
            else:
                raise RuntimeError("Unknown transmission response")

            # Имя используется только для информационных сообщений в журнале.
            # Если Transmission не вернул name, выводим 'unknown'.
            torrent_name = torrent_info.get("name", "unknown")

            # ------------------------------------------------------------------
            # Проверяем добавление и назначаем метку Jellyfin
            # ------------------------------------------------------------------

            # Небольшая пауза даёт Transmission время обновить список торрентов
            # после команды добавления.
            time.sleep(1)

            # Читаем актуальный список, чтобы подтвердить появление торрента.
            torrents = list_full()

            # Определяем хеш в порядке приоритета:
            # 1) hashString из ответа;
            # 2) альтернативное написание hash_string;
            # 3) заранее извлечённый BTIH magnet-ссылки.
            # Получаем hash из ответа Transmission.
            actual_hash = (
                torrent_info.get("hashString")
                or torrent_info.get("hash_string")
                or torrent_hash
            )

            # Без хеша нельзя надёжно сопоставить ответ с конкретным торрентом.
            if not actual_hash:
                # Записываем диагностическую причину и возвращаем статус error.
                logger.red("Cannot verify torrent: hash is missing")
                return "error"

            # Ищем в полном списке именно тот торрент, который только что добавляли.
            # Ищем именно добавленный торрент.
            found_torrent = None

                # Перебираем все торренты, возвращённые list_full().
            for torrent in torrents:
                    # Читаем основной или альтернативный ключ хеша;
                    # если оба отсутствуют, используем пустую строку.
                current_hash = (
                    torrent.get("hashString")
                    or torrent.get("hash_string")
                    or ""
                )

                # Сравниваем хеши без учёта регистра.
                if current_hash.lower() == actual_hash.lower():
                    # Сохраняем найденный объект целиком.
                    found_torrent = torrent
                    # После совпадения дальнейший перебор не нужен.
                    break

            # Если совпадения нет, сервер пока не показывает добавленный торрент.
            if not found_torrent:
                # Предупреждаем в журнале и переходим к следующей попытке цикла.
                logger.yellow(
                    f"Torrent not found after add: {actual_hash}"
                )
                continue

            # После подтверждения наличия выводим сообщение в зависимости от статуса.
            if status == "success":
                # Новый торрент успешно добавлен.
                logger.log(f"Added: {torrent_name}")
            # Отдельная ветка для уже существующего торрента.
            elif status == "duplicate":
                # Дубликат найден; операция не трактуется как ошибка.
                logger.yellow(f"Already exists: {torrent_name}")

            # Если вызывающий код передал label, пытаемся назначить её найденному торренту.
            # Назначаем метку выбранной медиатеки.
                # _set_label самостоятельно проверяет фактическое наличие метки.
                # Возвращаемое здесь значение не меняет status операции добавления.
            if label:
                _set_label(actual_hash, label)

            # Возвращаем success или duplicate после проверки наличия торрента.
            return status

        # Сюда попадают ошибки RPC, неожиданные ответы и другие исключения
        # внутри текущей попытки добавления/проверки.
        except Exception as e:
            # Если это последняя разрешённая попытка, повторять запрос больше нельзя.
            if attempt == max_retries:
                # Фиксируем окончательный отказ.
                logger.red(f"Transmission add failed: {e}")
                # Возвращаем строковый статус, ожидаемый вызывающим handlers.py.
                return "error"

            # Для промежуточной ошибки увеличиваем задержку линейно:
            # первая пауза — 1 секунда, вторая — 2 секунды и т.д.
            delay = 1 + attempt
            # Логируем номер текущей попытки, причину и длительность ожидания.
            logger.yellow(f"Transmission error (attempt {attempt+1}): {e}, retry in {delay}s")
            # Перед следующей попыткой выдерживаем рассчитанную паузу.
            time.sleep(delay)

# Защитный возврат: если цикл завершился без явного return, сообщаем об ошибке.
    return "error"
