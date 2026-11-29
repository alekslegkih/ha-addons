import time
import base64
import re
import requests

from teletorrent.core.logger import get_logger

logger = get_logger(__name__)


# ------------------------------------------------------------------------------
# Internal state
# ------------------------------------------------------------------------------

_session = None
_url = None
_auth = None

# Transmission требует session id
_session_id = None


# ------------------------------------------------------------------------------
# Инициализация
# ------------------------------------------------------------------------------
def init(config):
    # Инициализация клиента Transmission и проверка доступности RPC.

    global _session, _url, _auth, _session_id

    tcfg = config["transmission"]

    _url = tcfg["url"]

    auth = tcfg.get("auth")
    _auth = tuple(auth) if auth else None

    _session = requests.Session()
    _session_id = None

    logger.log(f"Transmission client initialized: {_url}")

    # Проверяем доступность Transmission через RPC.
    try:
        response = _rpc_call({
            "method": "session-get"
        })

        if response.get("result") != "success":
            raise RuntimeError(
                f"Unexpected Transmission RPC response: {response}"
            )

        logger.log("Transmission connection verified")

    except Exception as e:
        logger.red(f"Transmission initialization failed: {e}")
        raise RuntimeError(
            f"Transmission is unavailable: {e}"
        ) from e


# ------------------------------------------------------------------------------
# Cлужба внутренних запросов
# ------------------------------------------------------------------------------
def _rpc_call(payload, timeout=30):
    # Выполняет RPC запрос к Transmission.

    global _session_id

    headers = {}

    for _ in range(2):  # максимум 2 попытки (обновление session_id)
        if _session_id:
            headers["X-Transmission-Session-Id"] = _session_id

        r = _session.post(
            _url,
            json=payload,
            headers=headers,
            auth=_auth,
            timeout=timeout
        )

        # Transmission требует session id
        if r.status_code == 409:
            _session_id = r.headers.get("X-Transmission-Session-Id")
            continue

        r.raise_for_status()
        return r.json()

    raise RuntimeError("Transmission RPC failed (session negotiation)")


# ------------------------------------------------------------------------------
# Публичный API: список торрентов
# ------------------------------------------------------------------------------
def list_full():
    # Получает список всех торрентов.
    # Используется для проверки действительно ли торрент добавился.

    payload = {
        "method": "torrent-get",
        "arguments": {
            "fields": ["hashString", "name", "status", "labels"]
        }
    }

    data = _rpc_call(payload)

    return data.get("arguments", {}).get("torrents", [])

# ------------------------------------------------------------------------------
# Назначение и проверка метки Jellyfin
# ------------------------------------------------------------------------------
def _set_label(torrent_hash, label):
    # Назначает метку торренту и проверяет результат через torrent-get.

    if not torrent_hash or not label:
        logger.red("Cannot set Transmission label: hash or label is empty")
        return False

    logger.log(
        f"Setting Transmission label: hash={torrent_hash}, label={label}"
    )

    payload = {
        "method": "torrent-set",
        "arguments": {
            "ids": [torrent_hash],
            "labels": [label]
        }
    }

    try:
        # Отправляем отдельный RPC-запрос на назначение метки.
        response = _rpc_call(payload)

        logger.log(
            f"Transmission label RPC response: "
            f"{response.get('result', 'no result field')}"
        )

        # Повторно запрашиваем список торрентов вместе с метками.
        torrents = list_full()

        for torrent in torrents:
            current_hash = torrent.get("hashString", "")

            if current_hash.lower() != torrent_hash.lower():
                continue

            current_labels = torrent.get("labels", [])

            logger.log(
                f"Transmission labels after update: {current_labels}"
            )

            if label in current_labels:
                logger.log(f"Transmission label confirmed: {label}")
                return True

            logger.red(
                f"Transmission label verification failed: "
                f"expected={label}, actual={current_labels}"
            )
            return False

        logger.red(
            f"Torrent not found during label verification: {torrent_hash}"
        )
        return False

    except Exception as e:
        logger.red(f"Transmission label assignment failed: {e}")
        return False

# ------------------------------------------------------------------------------
# Публичный API: ДОбавляем torrent / magnet ссылку
# ------------------------------------------------------------------------------
def add(magnet=None, torrent_bytes=None, max_retries=2, label=None):
    # Добавляет torrent или magnet в Transmission.
    # Возвращает:
    # - success
    # - duplicate
    # - error

    if not magnet and not torrent_bytes:
        raise ValueError("magnet or torrent_bytes required")

    # Определяем hash (для проверки magnet)
    torrent_hash = None

    if magnet:
        m = re.search(r"btih:([a-fA-F0-9]+)", magnet)
        if m:
            torrent_hash = m.group(1).lower()

    # Собираем payload для Transmission RPC.
    def build_payload():
        arguments = {}

        if magnet:
            arguments["filename"] = magnet
        else:
            arguments["metainfo"] = base64.b64encode(
                torrent_bytes
            ).decode()

        return {
            "method": "torrent-add",
            "arguments": arguments
        }

    # Основной цикл retry
    for attempt in range(max_retries + 1):
        try:
            if attempt == 0:
                if magnet:
                    logger.log(f"Add magnet: {magnet[:60]}...")
                else:
                    logger.log(f"Add torrent file ({len(torrent_bytes)} bytes)")

            payload = build_payload()

            data = _rpc_call(payload)

            result = data.get("arguments", {})

            torrent_info = None

            if "torrent-added" in result:
                status = "success"
                torrent_info = result["torrent-added"]
            elif "torrent-duplicate" in result:
                status = "duplicate"
                torrent_info = result["torrent-duplicate"]
            else:
                raise RuntimeError("Unknown transmission response")

            torrent_name = torrent_info.get("name", "unknown")

            # ------------------------------------------------------------------
            # Проверяем добавление и назначаем метку Jellyfin
            # ------------------------------------------------------------------

            time.sleep(1)

            torrents = list_full()

            # Получаем hash из ответа Transmission.
            actual_hash = (
                torrent_info.get("hashString")
                or torrent_info.get("hash_string")
                or torrent_hash
            )

            if not actual_hash:
                logger.red("Cannot verify torrent: hash is missing")
                return "error"

            # Ищем именно добавленный торрент.
            found_torrent = None

            for torrent in torrents:
                current_hash = (
                    torrent.get("hashString")
                    or torrent.get("hash_string")
                    or ""
                )

                if current_hash.lower() == actual_hash.lower():
                    found_torrent = torrent
                    break

            if not found_torrent:
                logger.yellow(
                    f"Torrent not found after add: {actual_hash}"
                )
                continue

            if status == "success":
                logger.log(f"Added: {torrent_name}")
            elif status == "duplicate":
                logger.yellow(f"Already exists: {torrent_name}")

            # Назначаем метку выбранной медиатеки.
            if label:
                _set_label(actual_hash, label)

            return status

        except Exception as e:
            if attempt == max_retries:
                logger.red(f"Transmission add failed: {e}")
                return "error"

            delay = 1 + attempt
            logger.yellow(f"Transmission error (attempt {attempt+1}): {e}, retry in {delay}s")
            time.sleep(delay)

    return "error"
