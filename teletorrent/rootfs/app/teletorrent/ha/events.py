# os читает переменные окружения, в которых передаётся токен Supervisor.
import os
# json сериализует данные события в формат тела HTTP-запроса.
import json
# urllib.request формирует и отправляет HTTP-запрос в Home Assistant Supervisor.
import urllib.request
# logging предоставляет стандартный логгер для диагностических сообщений.
import logging

# ------------------------------------------------------------------
# Константы
# ------------------------------------------------------------------

# Префикс пространства имён событий, отправляемых этим приложением.
DOMAIN = "teletorrent"
# Базовый endpoint Home Assistant Supervisor для публикации событий.
SUPERVISOR_URL = "http://supervisor/core/api/events"
# Максимальное время ожидания HTTP-ответа в секундах.
TIMEOUT = 3

# ------------------------------------------------------------------
# Runtime state
# ------------------------------------------------------------------

# Токен авторизации читается один раз при импорте модуля из окружения.
_TOKEN = os.getenv("SUPERVISOR_TOKEN")
# Интеграция считается доступной, только если токен непустой.
_ENABLED = bool(_TOKEN)

# Отдельный логгер интеграции Home Assistant.
_logger = logging.getLogger("teletorrent.events")

# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _build_event_name(name: str) -> str:
    # Добавляет общий доменный префикс к короткому имени события.
    # Например, имя вида 'torrent_added' превращается в 'teletorrent.torrent_added'.
    return f"{DOMAIN}.{name}"


def _post(event_type: str, payload: dict) -> None:
    # Формирует и выполняет POST-запрос к API событий Home Assistant.
    # event_type — полное имя события, payload — словарь с его данными.
    # Конечный URL включает базовый endpoint и полное имя события.
    url = f"{SUPERVISOR_URL}/{event_type}"
    # Сериализуем словарь в JSON и кодируем строку в UTF-8 для HTTP-тела.
    data = json.dumps(payload).encode("utf-8")

    # Создаём POST-запрос. Токен Supervisor передаётся как Bearer-токен,
    # а Content-Type указывает, что тело запроса содержит JSON.
    req = urllib.request.Request(
        url,
        data=data,
        headers={
            "Authorization": f"Bearer {_TOKEN}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    # Отправляем запрос с ограничением времени ожидания и закрываем ответ,
    # поскольку содержимое ответа здесь не используется.
    urllib.request.urlopen(req, timeout=TIMEOUT).close()

# ------------------------------------------------------------------
# Публичное API
# ------------------------------------------------------------------

def emit(name: str, data: dict | None = None) -> None:
    # Публичная точка входа для отправки события в Home Assistant.
    # name — короткое имя события; data — необязательный словарь атрибутов.
    """Send event to Home Assistant event bus."""

    # Если токен Supervisor отсутствует, интеграция отключена:
    # завершаем функцию без сетевого запроса.
    if not _ENABLED:
        return

    # Ошибки формирования или отправки события перехватываются ниже,
    # чтобы сбой интеграции не прерывал основной процесс приложения.
    try:
        # Формируем полное имя события с доменным префиксом.
        event_type = _build_event_name(name)
        # Передаём пустой словарь, если data равен None или другому пустому значению.
        _post(event_type, data or {})

        # Фиксируем успешную отправку в информационном журнале.
        _logger.info(f"Event sent: {event_type}")

    # Перехватываем исключения отправки (включая сетевые и HTTP-ошибки).
    except Exception as exc:
        # Не прерываем работу основного сервиса из-за недоступности Home Assistant.
        _logger.warning(f"Event send failed: {exc}")
