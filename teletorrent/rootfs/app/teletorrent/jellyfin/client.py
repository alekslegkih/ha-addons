import requests

from teletorrent.core.logger import get_logger

logger = get_logger(__name__)


# ------------------------------------------------------------------------------
# Internal state
# ------------------------------------------------------------------------------

_enabled = True
_session = None
_url = None
_api_key = None


# ------------------------------------------------------------------------------
# Инициализация
# ------------------------------------------------------------------------------
def init(config):
    # Инициализация клиента Jellyfin и проверка доступности API.

    global _session, _url, _api_key, _enabled

    jcfg = config.get("jellyfin", {})

    _enabled = jcfg.get("enabled", True)
    _url = jcfg.get("url")
    _api_key = jcfg.get("api_key")

    # Если Jellyfin выключен — подключение не требуется.
    if not _enabled:
        _session = None
        logger.log("Jellyfin integration disabled")
        return

    _session = requests.Session()

    # Проверяем обязательные параметры конфигурации.
    if not _url or not _api_key:
        logger.red(
            "Jellyfin is enabled but not configured: "
            "host or api_key is missing"
        )
        raise SystemExit(1)

    logger.log(f"Jellyfin client initialized: {_url}")

    # Проверяем доступность Jellyfin API.
    try:
        _api_get("/System/Info")
        logger.log("Jellyfin connection verified")
    except Exception as e:
        logger.red(f"Jellyfin is unavailable: {e}")
        raise SystemExit(1)


# ------------------------------------------------------------------------------
# Внутренний запрос
# ------------------------------------------------------------------------------

def _api_get(endpoint, timeout=10):
    # Выполняет GET-запрос к Jellyfin API.

    if not _session or not _url or not _api_key:
        raise RuntimeError("Jellyfin is not configured")

    url = f"{_url.rstrip('/')}/{endpoint.lstrip('/')}"

    headers = {
        "Authorization": f'MediaBrowser Token="{_api_key}"',
        "Accept": "application/json"
    }

    response = _session.get(
        url,
        headers=headers,
        timeout=timeout
    )

    response.raise_for_status()

    return response.json()


# ------------------------------------------------------------------------------
# Публичный API: список медиатек
# ------------------------------------------------------------------------------

def list_libraries():
    # Получает список медиатек Jellyfin.

    if not _enabled:
        return []

    data = _api_get("/Library/VirtualFolders")

    if not isinstance(data, list):
        raise RuntimeError("Unexpected Jellyfin response: expected a list")

    libraries = []

    for item in data:
        libraries.append({
            "name": item.get("Name"),
            "collection_type": item.get("CollectionType"),
            "locations": item.get("Locations", []),
            "item_id": item.get("ItemId")
        })

    logger.log(f"Jellyfin libraries received: {len(libraries)}")

    return libraries
