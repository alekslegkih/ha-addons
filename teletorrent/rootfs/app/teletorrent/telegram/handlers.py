# uuid создаёт уникальный короткий идентификатор для каждого запроса выбора медиатеки.
import uuid

# ------------------------------------------------------------------------------
# Runtime state: ожидающие выбора торренты
# ------------------------------------------------------------------------------

# Ключ — (chat_id, user_id).
# Состояние существует только в памяти и сбрасывается при перезапуске.
# Временное хранилище незавершённых сценариев выбора Jellyfin.
# Ключ (chat_id, user_id) не позволяет смешивать запросы разных пользователей/чатов.
# Значения существуют только в памяти процесса: после перезапуска ожидающие запросы теряются.
_pending_torrents = {}


# ------------------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------------------

def t(lang, section, key, **kwargs):
    """Получает строку из языкового словаря и подставляет именованные параметры.

    lang: загруженный словарь локализации.
    section: раздел словаря (например, start, errors, magnet или torrent).
    key: ключ сообщения внутри раздела.
    kwargs: значения для placeholders вида {user} в шаблоне.
    Если раздел или ключ отсутствует, в качестве текста используется сам key.
    """
    # Доступ к языковым сообщениям.

    # Два get() защищают от отсутствующего раздела и отсутствующего ключа.
    text = lang.get(section, {}).get(key, key)
    return text.format(**kwargs)


# ------------------------------------------------------------------------------
# Transmission: передача торрента
# ------------------------------------------------------------------------------

def _add_torrent(ctx, chat_id, user_name, torrent_data, label=None):
    """Передаёт подготовленные magnet-данные или байты .torrent в Transmission.

    ctx: общий контекст зависимостей, собранный Worker.
    chat_id: чат, куда отправить результат операции.
    user_name: отображаемое имя пользователя для текста и события.
    torrent_data: словарь с type и данными magnet либо torrent_bytes/filename.
    label: необязательная метка Transmission; для Jellyfin имеет вид jf_<ItemId>.
    """
    # Передаёт magnet или .torrent в Transmission.

    send = ctx["send"]
    transmission = ctx["transmission"]
    emit = ctx["emit"]
    lang = ctx["lang"]

    # type определяет, какой аргумент передавать клиенту Transmission.
    torrent_type = torrent_data["type"]

    # Ветка magnet передаёт magnet-ссылку; все остальные типы попадают в ветку .torrent.
    if torrent_type == "magnet":
        result = transmission(
            magnet=torrent_data["magnet"],
            label=label
        )
        section = "magnet"

    else:
        result = transmission(
            torrent_bytes=torrent_data["torrent_bytes"],
            label=label
        )
        section = "torrent"

    # Формируем ответ пользователю.
    status_map = {
        "success": "added",
        "duplicate": "duplicate",
        "error": "error"
    }

    # Неизвестный ответ Transmission тоже отображаем как ошибку, чтобы не получить KeyError.
    status_key = status_map.get(result, "error")

    # Отправляем локализованный результат пользователю; user подставляется в шаблон.
    send(
        chat_id,
        t(lang, section, status_key, user=user_name)
    )

    # Формируем событие Home Assistant.
    # Событие содержит причину операции и имя пользователя; дополнительные поля
    # добавляются ниже в зависимости от выбранной медиатеки и типа торрента.
    event = {
        "reason": f"{torrent_type}_{result}",
        "user_name": user_name
    }

    # Если передана метка Jellyfin, убираем служебный префикс jf_ для события HA.
    if label:
        event["library_id"] = (
            label[3:] if label.startswith("jf_") else label
        )

    # Для загруженного файла дополнительно передаём исходное имя файла.
    if torrent_type == "torrent":
        event["name"] = torrent_data["filename"]

    emit("event", event)


# ------------------------------------------------------------------------------
# Jellyfin: показать список медиатек
# ------------------------------------------------------------------------------

def _request_libraries(ctx, chat_id, user_id, user_name, torrent_data):
    """Решает, нужно ли показать выбор медиатеки Jellyfin перед добавлением торрента.

    ctx: зависимости Worker, включая Jellyfin, отправку сообщений и Transmission.
    chat_id/user_id: идентификаторы чата и пользователя для ответа и временного состояния.
    user_name: имя пользователя для последующих уведомлений.
    torrent_data: подготовленные данные magnet или .torrent.
    Если Jellyfin выключен, торрент сразу передаётся в Transmission.
    Иначе формируется inline-клавиатура и сохраняется ожидающий запрос.
    """
    # Получает актуальные медиатеки и показывает inline-кнопки.

    send = ctx["send"]
    jellyfin = ctx["jellyfin"]

    # Если Jellyfin отключён — сразу передаём торрент в Transmission.
    # По умолчанию флаг считается включённым, если ключ отсутствует в ctx.
    # При False выбор медиатеки пропускается и используется обычное добавление.
    if not ctx.get("jellyfin_enabled", True):
        _add_torrent(ctx, chat_id, user_name, torrent_data)
        return

    # Получаем актуальный список медиатек; ошибка соединения/клиента не прерывает Worker.
    try:
        libraries = jellyfin()
    except Exception:
        send(chat_id, "❌ Не удалось получить список медиатек Jellyfin.")
        return

    # Пустой список означает, что показывать пользователю нечего.
    if not libraries:
        send(chat_id, "В Jellyfin нет доступных медиатек.")
        return

    # Создаём уникальный идентификатор текущего запроса.
    # Берём первые 8 hex-символов UUID; этот ID связывает кнопку с текущим запросом.
    request_id = uuid.uuid4().hex[:8]

    keyboard = []
    available_libraries = {}

    # Для каждой медиатеки проверяем обязательные поля и строим кнопку выбора.
    for library in libraries:
        item_id = library.get("item_id")
        name = library.get("name")
        collection_type = str(library.get("collection_type") or "").lower()

        # Служебную медиатеку коллекций Jellyfin не предлагаем пользователю.
        # boxsets — служебная коллекция наборов/коллекций; её не предлагаем как библиотеку.
        if collection_type == "boxsets":
            continue

        # Без ItemId нельзя сформировать callback, без имени — понятную подпись кнопки.
        if not item_id or not name:
            continue

        # Приводим ID к строке, поскольку callback_data передаётся как текст.
        item_id = str(item_id)
        available_libraries[item_id] = library

        # Каждая медиатека помещается в отдельную строку inline-клавиатуры.
        # callback_data содержит тип действия, ID запроса и ID медиатеки.
        keyboard.append([{
            "text": name,
            "callback_data": f"jf:{request_id}:{item_id}"
        }])

    # Если все записи были отфильтрованы или некорректны, кнопки не создаём.
    if not keyboard:
        send(chat_id, "Не удалось сформировать список медиатек.")
        return

    # Ключ временного состояния: чат и пользователь.
    # По этому составному ключу callback позже найдёт именно запрос этого пользователя.
    key = (chat_id, user_id)

    # Сохраняем торрент и идентификатор запроса до выбора пользователя.
    # До выбора сохраняем исходный торрент, пользователя и допустимые медиатеки.
    # Новая запись с тем же ключом заменит предыдущий ожидающий запрос этого пользователя.
    _pending_torrents[key] = {
        "request_id": request_id,
        "user_name": user_name,
        "torrent_data": torrent_data,
        "libraries": available_libraries
    }

    # Показываем кнопки выбора.
    # Отправляем сообщение с inline-клавиатурой; send возвращает признак успеха.
    result = send(
        chat_id,
        "Выберите медиатеку:",
        reply_markup={
            "inline_keyboard": keyboard
        }
    )

    # Если сообщение не отправилось — удаляем временное состояние.
    # Если сообщение с кнопками не отправлено, сценарий выбора становится недоступен;
    # поэтому удаляем сохранённые временные данные.
    if not result:
        _pending_torrents.pop(key, None)


# ------------------------------------------------------------------------------
# Обработчик текстовых сообщений и magnet
# ------------------------------------------------------------------------------

def handle_text(ctx, msg, user_name):
    """Обрабатывает текстовые сообщения: /start, /help и magnet-ссылки.

    ctx: общий контекст зависимостей.
    msg: объект message Telegram.
    user_name: имя авторизованного пользователя.
    Возвращает True, если сообщение распознано и обработано этим handler;
    False означает, что Worker может ответить сообщением unknown_input.
    """
    # Обрабатывает команды и magnet-ссылки.

    send = ctx["send"]
    lang = ctx["lang"]

    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]
    # Отсутствующий text превращается в пустую строку; strip убирает пробелы по краям.
    text = msg.get("text", "").strip()

    # /start и /help
    # Обе команды используют один и тот же приветственный/справочный текст.
    if text in ("/start", "/help"):
        send(chat_id, t(lang, "start", "text"))
        return True

    # Проверка magnet.
    # Поддерживается magnet-ссылка с ожидаемым префиксом BitTorrent info-hash.
    # Другой текст не обрабатываем и сообщаем Worker через False.
    if not text.startswith("magnet:?xt=urn:btih:"):
        return False

    # Передаём торрент на обработку.
    # При включённом Jellyfin будет предложен выбор медиатеки.
    # При выключенном — торрент сразу уйдёт в Transmission.
    _request_libraries(
        ctx,
        chat_id,
        user_id,
        user_name,
        {
            "type": "magnet",
            "magnet": text
        }
    )

    return True


# ------------------------------------------------------------------------------
# Обработчик .torrent файлов
# ------------------------------------------------------------------------------

def handle_document(ctx, msg, user_name):
    """Обрабатывает документ Telegram как потенциальный .torrent-файл.

    ctx: общий контекст, включая download_file и emit.
    msg: объект message с полем document.
    user_name: имя пользователя для локализованных ответов и событий.
    Возвращаемого значения нет: результат сообщается через Telegram/HA.
    """
    # Скачивает .torrent и передаёт его на обработку.

    send = ctx["send"]
    lang = ctx["lang"]
    download_file = ctx["download_file"]

    chat_id = msg["chat"]["id"]
    user_id = msg["from"]["id"]

    doc = msg["document"]
    # Имя может отсутствовать; в таком случае проверка расширения не пройдёт.
    filename = doc.get("file_name", "")

    # Проверка расширения.
    # Проверяем расширение без учёта регистра: .torrent, .TORRENT и т. п.
    if not filename.lower().endswith(".torrent"):
        send(chat_id, t(lang, "errors", "invalid_file", user=user_name))

        # Невалидный тип файла также фиксируется отдельным событием Home Assistant.
        ctx["emit"]("event", {
            "reason": "invalid_input",
            "type": "file",
            "name": filename,
            "user_name": user_name
        })

        return

    # Скачивание файла из Telegram.
    # file_id — Telegram ID файла; download_file возвращает бинарное содержимое.
    try:
        file_data = download_file(doc["file_id"])
    except Exception:
        send(chat_id, t(lang, "errors", "download_failed", user=user_name))
        return

    # Передаём торрент на обработку.
    # При включённом Jellyfin будет предложен выбор медиатеки.
    # При выключенном — торрент сразу уйдёт в Transmission.
    _request_libraries(
        ctx,
        chat_id,
        user_id,
        user_name,
        {
            "type": "torrent",
            "torrent_bytes": file_data,
            "filename": filename
        }
    )


# ------------------------------------------------------------------------------
# Callback Query: пользователь выбрал медиатеку
# ------------------------------------------------------------------------------

def handle_callback(ctx, callback):
    """Обрабатывает нажатие кнопки выбора медиатеки Jellyfin.

    ctx: общий контекст, включая подтверждение callback, удаление клавиатуры
         и функции передачи торрента.
    callback: объект callback_query от Telegram.
    Проверяет принадлежность запроса пользователю, актуальность кнопки и ItemId.
    """
    # Обрабатывает нажатие inline-кнопки выбора медиатеки.

    answer = ctx["answer_callback"]

    callback_id = callback["id"]
    user_id = callback["from"]["id"]

    # В callback.message находится исходное сообщение с inline-клавиатурой.
    # Для inline-сообщений без обычного chat эти поля могут отсутствовать.
    message = callback.get("message", {})
    chat_id = message.get("chat", {}).get("id")
    data = callback.get("data", "")

    # Обрабатываем только callback с ожидаемым префиксом jf: и известным чатом.
    if not chat_id or not data.startswith("jf:"):
        answer(callback_id)
        return

    key = (chat_id, user_id)
    # Ищем ожидающий торрент по паре чат + пользователь; .get не создаёт запись.
    pending = _pending_torrents.get(key)

    # Проверяем, что у пользователя есть ожидающий торрент.
    if not pending:
        answer(
            callback_id,
            "Запрос устарел. Отправьте торрент ещё раз."
        )
        return

    # Разбираем callback_data: jf:request_id:item_id.
    # Ограничение maxsplit=2 даёт ровно три логические части даже при ':' в хвосте.
    parts = data.split(":", 2)

    if len(parts) != 3:
        answer(callback_id, "Некорректная кнопка.")
        return

    # Первая часть — префикс jf; вторая — ID запроса; третья — ItemId Jellyfin.
    _, request_id, item_id = parts

    # Проверяем, что кнопка относится к последнему ожидающему торренту.
    if request_id != pending["request_id"]:
        answer(
            callback_id,
            "Эта кнопка устарела. Выберите медиатеку в последнем сообщении."
        )
        return

    # Проверяем, что ItemId есть в списке показанных медиатек.
    # Проверяем ID по сохранённому списку: произвольный ItemId из callback не принимается.
    library = pending["libraries"].get(item_id)

    if not library:
        answer(callback_id, "Неизвестная медиатека.")
        return

    # Подтверждаем выбор пользователю; это также закрывает индикатор ожидания Telegram.
    answer(callback_id, f"Выбрано: {library['name']}")

    # Убираем inline-клавиатуру после успешного выбора.
    # Ошибка удаления клавиатуры не должна мешать добавлению торрента.
    message_id = message.get("message_id")
    if message_id:
        try:
            ctx["remove_keyboard"](chat_id, message_id)
        except Exception:
            pass

    # Извлекаем данные именно того торрента, для которого была показана эта клавиатура.
    torrent_data = pending["torrent_data"]

    # Формируем метку на основе ItemId выбранной медиатеки Jellyfin.
    # Префикс jf_ позволяет другим частям проекта распознать метку Jellyfin.
    label = f"jf_{item_id}"

    # Передаём торрент в Transmission.
    # Временное состояние удаляется даже при ошибке передачи.
    try:
        _add_torrent(
            ctx,
            chat_id,
            pending["user_name"],
            torrent_data,
            label=label
        )
    finally:
        # Удаляем ожидающее состояние и при успехе, и при исключении из _add_torrent.
        # default None делает pop безопасным, даже если запись уже была удалена.
        _pending_torrents.pop(key, None)
