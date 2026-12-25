# time нужен для расчёта интервалов между отправками и пауз при повторных попытках.
import time
# requests предоставляет HTTP-клиент для обращения к Telegram Bot API.
import requests
# re используется для поиска и маскировки токена в тексте ошибок.
import re


from teletorrent.core.logger import get_logger

# Логгер получает имя текущего модуля; это помогает определить источник записи в журнале.
logger = get_logger(__name__)

# ------------------------------------------------------------------------------
# Internal state
# ------------------------------------------------------------------------------

# Глобальная HTTP-сессия и токен заполняются функцией init() до первого API-вызова.
# None означает, что слой Telegram API ещё не инициализирован.
_session = None
_token = None

# rate limit состояние
# Время последней успешной отправки любого сообщения.
# Словарь хранит время последней успешной отправки отдельно для каждого chat_id.
_last_send_time = 0.0
_user_last_send = {}


# ------------------------------------------------------------------------------
# Init
# ------------------------------------------------------------------------------
def init(config):
    """Подготавливает общий HTTP-клиент Telegram и применяет сетевые настройки.

    config: общий словарь конфигурации приложения; ожидается секция telegram
            с обязательным token и необязательная секция proxy.
    Возвращаемого значения нет: функция заполняет глобальное состояние модуля.
    """
    # Инициализация Telegram API слоя.
    # - сохраняет token
    # - создаёт requests.Session
    # - настраивает proxy (если есть)
    # - сбрасывает rate-limit состояние

    global _session, _token, _last_send_time, _user_last_send

    # Токен обязателен: прямой доступ через [] вызовет KeyError, если ключ отсутствует.
    _token = config["telegram"]["token"]

    # создаём session
    # Session переиспользует HTTP-соединения между запросами и хранит общие настройки.
    _session = requests.Session()

    # proxy
    # Отсутствующая секция proxy трактуется как пустая конфигурация прокси.
    proxy_cfg = config.get("proxy", {})

    # Прокси включается только при одновременном наличии enabled и непустого url.
    if proxy_cfg.get("enabled") and proxy_cfg.get("url"):
        _session.proxies = {
            "http": proxy_cfg["url"],
            "https": proxy_cfg["url"],
        }

        logger.log(f"Proxy enabled: {_mask_proxy(proxy_cfg['url'])}")

    # сбрасываем лимиты
    # При повторной инициализации обнуляем историю лимитов, чтобы не использовать
    # временные отметки, оставшиеся от предыдущей сессии работы модуля.
    _last_send_time = 0.0
    _user_last_send = {}

    logger.log("Telegram API initialized")

# ------------------------------------------------------------------------------
# Масируем пароль в логах
# ------------------------------------------------------------------------------
def _mask_proxy(url):
    """Скрывает пароль в URL прокси перед записью адреса в лог.

    url: строка URL прокси. Если распознать credentials не удаётся,
         исходная строка возвращается без изменений.
    """
    # Маскирует пароль в proxy URL:

    try:
        if "@" not in url:
            return url

        # Разделяем URL на часть с учётными данными и адрес сервера прокси.
        # maxsplit=1 сохраняет символы @, если они присутствуют в остатке URL.
        creds, rest = url.split("@", 1)

        if ":" in creds:
            # Последний двоеточие отделяет пароль; имя пользователя и схему сохраняем.
            scheme_and_user, _ = creds.rsplit(":", 1)
            return f"{scheme_and_user}:***@{rest}"

        return url
    except Exception:
        return url

# ------------------------------------------------------------------------------
# Масируем токен в логах
# ------------------------------------------------------------------------------
def sanitize_error(e):
    """Возвращает текст исключения, в котором Telegram bot token замаскирован.

    e: объект исключения или другое значение, преобразуемое в строку.
    """
    # Маскирует токен в логах ошибок
    msg = str(e)
    return re.sub(r"bot\d+:[\w-]+", "bot***TOKEN***", msg)

# ------------------------------------------------------------------------------
# Low-level API
# ------------------------------------------------------------------------------
def telegram_api(method, params=None, timeout=35):
    """Выполняет POST-запрос к указанному методу Telegram Bot API.

    method: имя метода API, например getUpdates или sendMessage.
    params: словарь параметров запроса; None заменяется на пустой словарь.
    timeout: максимальное время ожидания HTTP-ответа в секундах.
    Возвращает полный JSON-ответ Telegram в виде словаря.
    При неинициализированном клиенте, HTTP-ошибке или ok=false выбрасывает исключение.
    """
    # Низкоуровневый вызов Telegram API.
    # - делает POST
    # - проверяет HTTP статус
    # - проверяет поле ok
    # - возвращает JSON

    if _session is None or _token is None:
        raise RuntimeError("Telegram API not initialized")

    # Токен включён в URL согласно формату Telegram Bot API.
    url = f"https://api.telegram.org/bot{_token}/{method}"

    # json= сериализует параметры в JSON-тело POST-запроса.
    # params or {} гарантирует передачу объекта, даже если параметры не заданы.
    r = _session.post(url, json=params or {}, timeout=timeout)
    # HTTP-статусы 4xx/5xx превращаются в исключения requests.
    r.raise_for_status()

    # HTTP-успех ещё не гарантирует успех метода Telegram: проверяем JSON-поле ok.
    data = r.json()

    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")

    return data


# ------------------------------------------------------------------------------
# Rate limit helpers
# ------------------------------------------------------------------------------
def _wait_global_limit():
    """При необходимости выдерживает минимальную паузу между всеми отправками.

    Функция ничего не возвращает; при слишком коротком интервале блокирует поток.
    """
    # Глобальный лимит (~50ms между любыми сообщениями)

    global _last_send_time

    now = time.time()
    delta = now - _last_send_time

    min_interval = 0.05

    # Если с предыдущей отправки прошло меньше 50 мс, ждём остаток интервала.
    if delta < min_interval:
        time.sleep(min_interval - delta)


def _wait_user_limit(chat_id):
    """Ограничивает частоту отправки сообщений в конкретный чат.

    chat_id: идентификатор чата Telegram, используемый как ключ словаря лимитов.
    """
   # Лимит на пользователя (~500ms)

    global _user_last_send

    now = time.time()
    # Для чата без истории отправок используем 0: первая отправка не задерживается.
    last = _user_last_send.get(chat_id, 0)

    min_interval = 0.5

    delta = now - last

    if delta < min_interval:
        time.sleep(min_interval - delta)


# ------------------------------------------------------------------------------
# High-level API
# ------------------------------------------------------------------------------
def send_message(chat_id, text, reply_markup=None, max_retries=2):
    """Отправляет текстовое сообщение, соблюдая лимиты и повторяя неудачные запросы.

    chat_id: получатель сообщения.
    text: текст сообщения.
    reply_markup: необязательная Telegram-клавиатура в формате Bot API.
    max_retries: число повторов ПОСЛЕ первой попытки; всего попыток будет max_retries + 1.
    Возвращает True при успешной отправке и False, если все попытки завершились ошибкой.
    """
    # Отправка сообщения в Telegram с необязательной клавиатурой.

    global _last_send_time, _user_last_send

    params = {
        "chat_id": chat_id,
        "text": text
    }

    # Клавиатуру добавляем в параметры только по явному запросу вызывающего кода.
    if reply_markup is not None:
        params["reply_markup"] = reply_markup

    # attempt начинается с 0; поэтому max_retries=2 означает максимум три попытки.
    for attempt in range(max_retries + 1):
        try:
            # Применяем оба ограничения перед каждой попыткой отправки.
            _wait_global_limit()
            _wait_user_limit(chat_id)

            telegram_api("sendMessage", params)

            # Обновляем отметки только после успешного ответа Telegram.
            now = time.time()
            _last_send_time = now
            _user_last_send[chat_id] = now

            logger.magenta(f"Message sent to {chat_id}")

            return True

        except Exception as e:
            # На последней попытке прекращаем повторы и возвращаем False.
            if attempt == max_retries:
                logger.yellow(f"send_message failed after retries: {e}")
                return False

            # Линейная задержка перед повтором: 0.5, 1.0, 1.5... секунды.
            delay = 0.5 * (attempt + 1)
            logger.yellow(
                f"send_message error (attempt {attempt+1}): "
                f"{e}, retry in {delay}s"
            )

            time.sleep(delay)


# ------------------------------------------------------------------------------
# File API (Telegram-specific)
# ------------------------------------------------------------------------------

def download_file(file_id, timeout=35):
    """Скачивает файл Telegram и возвращает его содержимое в байтах.

    file_id: идентификатор файла из объекта document/photo и т. п.
    timeout: HTTP-таймаут непосредственно скачивания файла, в секундах.
    Сначала вызывается getFile для получения file_path, затем выполняется GET.
    """
    # Скачивает файл из Telegram по file_id.
    # - вызывает getFile → получает file_path
    # - скачивает файл по file_path
    # - возвращает bytes

    if _session is None or _token is None:
        raise RuntimeError("Telegram API not initialized")

    # 1. Получаем путь к файлу
    # getFile не скачивает содержимое, а возвращает метаданные и путь файла.
    data = telegram_api("getFile", {"file_id": file_id})

    # Извлекаем путь, который Telegram вернул в поле result.file_path.
    file_path = data["result"]["file_path"]

    # 2. Формируем URL
    file_url = f"https://api.telegram.org/file/bot{_token}/{file_path}"

    # 3. Скачиваем файл
    # Содержимое файла загружается отдельным GET-запросом по сформированному URL.
    r = _session.get(file_url, timeout=timeout)
    r.raise_for_status()

    # content — бинарное содержимое; например, его можно передать Transmission.
    return r.content

# ------------------------------------------------------------------------------
# Callback Query API
# ------------------------------------------------------------------------------

def answer_callback_query(callback_query_id, text=None):
    """Подтверждает callback от inline-кнопки, чтобы Telegram завершил индикатор ожидания.

    callback_query_id: ID конкретного callback-запроса.
    text: необязательное короткое уведомление, показываемое пользователю.
    Возвращает JSON-ответ telegram_api.
    """
    # Подтверждает нажатие inline-кнопки Telegram.

    params = {
        "callback_query_id": callback_query_id
    }

    # Поле text отправляем только если передана непустая строка.
    if text:
        params["text"] = text

    return telegram_api("answerCallbackQuery", params)


# ------------------------------------------------------------------------------
# Удаление inline-клавиатуры после выбора
# ------------------------------------------------------------------------------

def remove_inline_keyboard(chat_id, message_id):
    """Удаляет inline-кнопки у ранее отправленного сообщения.

    chat_id: чат, в котором находится сообщение.
    message_id: идентификатор сообщения с клавиатурой.
    Возвращает True при успехе и False при любой перехваченной ошибке.
    Само текстовое сообщение при этом остаётся в чате.
    """
    # Убирает кнопки выбора медиатеки, оставляя само сообщение.

    try:
        telegram_api(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                # Пустой inline_keyboard заменяет текущую клавиатуру и убирает кнопки.
                "reply_markup": {"inline_keyboard": []}
            }
        )
        logger.log(f"Inline keyboard removed: chat={chat_id}, message={message_id}")
        return True

    except Exception as e:
        logger.yellow(f"Failed to remove inline keyboard: {e}")
        return False
