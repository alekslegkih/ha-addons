# Файловый менеджер резервных копий: HTTP-интерфейс для просмотра и управления архивами.
#!/usr/bin/env python3

# os — пути и переменные окружения; re — очистка имён; sys — путь импорта и код завершения.
import os
import re
import sys
# shutil предоставляет операции перемещения и получение статистики дискового пространства.
import shutil
from pathlib import Path

# BASE указывает на корень приложения относительно расположения этого файла.
BASE = Path(__file__).resolve().parent.parent
# Добавляем корень проекта в начало sys.path, чтобы импортировать общие модули проекта.
sys.path.insert(0, str(BASE))

# Flask-компоненты: приложение, HTTP-запрос, генерация шаблонов и отдача файлов клиенту.
from flask import Flask, request, url_for, render_template, send_file

# Единый проектный логгер; разные функции используются для обычных и цветных сообщений.
from core.logger import (
    log_debug,
    log,
    log_green,
    log_yellow,
    log_red,
)

# Создаём Flask-приложение; __name__ помогает Flask определить расположение ресурсов.
app = Flask(__name__)

# Корневой каталог, которым файловый менеджер разрешает управлять.
TARGET_PATH = os.environ.get("TARGET_PATH")

# Если путь не передан через окружение, интерфейс использует временный каталог /tmp.
if not TARGET_PATH:
    log_yellow("TARGET_PATH not set, using /tmp")
    TARGET_PATH = "/tmp"

# Приводим корень к абсолютному пути, чтобы дальнейшие проверки сравнивали полные пути.
TARGET_PATH = os.path.abspath(TARGET_PATH)

# Разрешённые расширения резервных архивов, которые показываются и скачиваются.
VALID_SUFFIXES = (".tar", ".tar.gz")
# Временные файлы с таким окончанием исключаются из списка и загрузки.
EXCLUDED_SUFFIXES = (".part",)


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

# Проверяет, что относительный пользовательский путь остаётся внутри TARGET_PATH.
# path — путь от корня хранилища; fallback определяет поведение при выходе за границы.
# Возвращает абсолютный путь, TARGET_PATH при fallback=True или None при fallback=False.
def safe_path(path, fallback=True):
    # Склеиваем путь с корнем и нормализуем его (включая '..' и относительные сегменты).
    full_path = os.path.abspath(os.path.join(TARGET_PATH, path))

    # commonpath проверяет общий корень; несовпадение означает попытку выйти из хранилища.
    if os.path.commonpath([full_path, TARGET_PATH]) != TARGET_PATH:
        log_yellow(f"Blocked path traversal attempt: {path}")

        # Для вызывающих мест, которым нужен безопасный каталог по умолчанию, возвращаем корень.
        if fallback:
            return TARGET_PATH

        # Строгий режим сообщает вызывающему коду, что путь недопустим.
        return None

    return full_path


# Преобразует относительный путь в pathlib.Path, используя строгую проверку safe_path.
def fs_path(rel_path):
    # fallback=False не позволяет незаметно заменить некорректный путь корнем хранилища.
    path = safe_path(rel_path, fallback=False)

    # None передаётся дальше как признак недопустимого пути.
    if path is None:
        return None

    # Path предоставляет объектный интерфейс к файловой системе.
    return Path(path)


# Преобразует размер в байтах в удобную единицу измерения от B до PB.
def human_size(size):
    # Последовательно проверяем единицы; деление на 1024 переводит к следующему масштабу.
    for unit in ["B", "KB", "MB", "GB", "TB"]:
        # Пока значение помещается в текущую единицу, возвращаем его с одним знаком после запятой.
        if size < 1024:
            return f"{size:.1f} {unit}"

        # Если значение велико, переводим его из байтов/текущей единицы в следующую.
        size /= 1024

    # Значения, не поместившиеся до TB, отображаются в PB.
    return f"{size:.1f} PB"


# Очищает пользовательское имя файла или каталога перед созданием/переименованием.
def smart_filename(filename):
    # basename отбрасывает переданные компоненты пути: остаётся только имя.
    filename = os.path.basename(filename)

    # Оставляем латиницу, кириллицу, цифры, точку, подчёркивание, дефис и пробел.
    filename = re.sub(
        r"[^0-9A-Za-zА-Яа-яЁё._\- ]",
        "",
        filename
    )

    # Убираем пробелы по краям и возвращаем подготовленное имя.
    return filename.strip()


# Возвращает содержимое каталога: папки, подходящие архивы и путь к родителю.
def list_directory(rel_path):
    # Относительный путь обязательно проходит проверку границ хранилища.
    current_dir = safe_path(rel_path, fallback=False)

        # Ошибка поднимается выше, где HTTP-обработчик формирует ответ клиенту.
    if current_dir is None:
        raise RuntimeError("Invalid path")

    try:
        # Получаем имена всех объектов текущего каталога.
        entries = os.listdir(current_dir)
    # Ошибку файловой системы преобразуем в RuntimeError для единообразной обработки.
    except Exception as e:
        raise RuntimeError(str(e))

    # Папки отделяются от файлов и сортируются без учёта регистра.
    folders = sorted(
        [
            # Оставляем только каталоги; полный путь строится относительно текущей папки.
            entry
            for entry in entries
            if os.path.isdir(os.path.join(current_dir, entry))
        ],
        key=lambda value: value.lower()
    )

    # Список файлов собирается отдельно, чтобы применить фильтр архивных расширений.
    files = []

    # Проверяем каждую запись каталога.
    for entry in entries:
        full_path = os.path.join(current_dir, entry)

        # Каталоги и специальные объекты в список архивов не попадают.
        if not os.path.isfile(full_path):
            continue

        # Исключаем незавершённые/временные файлы с запрещённым суффиксом.
        if entry.endswith(EXCLUDED_SUFFIXES):
            continue

        # Показываем только файлы с разрешёнными расширениями .tar и .tar.gz.
        if not entry.endswith(VALID_SUFFIXES):
            continue

        # Для шаблона сохраняем имя и человекочитаемый размер файла.
        files.append({
            "name": entry,
            "size": human_size(os.path.getsize(full_path))
        })

    # Сортировка списка архивов по имени, без учёта регистра.
    files.sort(key=lambda value: value["name"].lower())

    # Родительский относительный путь нужен для навигации вверх; у корня родителя нет.
    parent = "/".join(rel_path.split("/")[:-1]) if rel_path else None

    # Возвращаем тройку, используемую веб-страницей и API списка.
    return folders, files, parent


# ------------------------------------------------------------------
# Main page
# ------------------------------------------------------------------

# Главная страница: GET / отображает текущий каталог и сводку по диску.
@app.route("/")
    # Параметр path из query string задаёт каталог относительно TARGET_PATH.
def index():

    # Убираем крайние '/', чтобы единообразно обрабатывать корень и вложенные каталоги.
    rel_path = request.args.get("path", "").strip("/")

    # Проверяем путь отдельно до чтения каталога, чтобы вернуть клиенту HTTP 400.
    current_dir = safe_path(rel_path, fallback=False)

        # Недопустимый путь не передаётся в list_directory.
    if current_dir is None:
        return "Invalid path", 400

    # Диагностическая запись о каталоге, который запросил пользователь.
    log_debug(f"Open path: /{rel_path}")

    # Ошибки чтения каталога превращаются в HTTP 500, а детали остаются в журнале.
    try:
        # Получаем отсортированные папки, архивы и родительский путь.
        folders, files_raw, parent = list_directory(rel_path)
    # Любое исключение при чтении каталога фиксируется и скрывается за общим ответом.
    except Exception as e:
        log_red(f"Failed to list directory {current_dir}: {e}")
        return "Error", 500

    # Преобразуем словари файлов в пары (имя, размер) — формат, ожидаемый шаблоном.
    files = [
        (
            file["name"],
            file["size"]
        )
        for file in files_raw
    ]

    # Получаем общий, занятый и свободный объём файловой системы TARGET_PATH.
    total, used, free = shutil.disk_usage(TARGET_PATH)

    # Рендерим HTML-шаблон и передаём ему данные навигации и статистику диска.
    return render_template(
        "index.html",
        folders=folders,
        files=files,
        current_path=rel_path,
        parent=parent,
        total_space=human_size(total),
        used_space=human_size(used),
        free_space=human_size(free)
    )


# ------------------------------------------------------------------
# Delete
# ------------------------------------------------------------------

# POST /delete/<subpath>: удаляет файл либо пустой каталог внутри хранилища.
@app.route("/delete/<path:subpath>", methods=["POST"])
    # Отображаемое имя используется в журнале; путь для операции проверяется отдельно.
def delete(subpath):

    # Извлекаем имя последнего компонента пути для логирования.
    name = os.path.basename(subpath)
    # fs_path блокирует пути за пределами TARGET_PATH.
    target = fs_path(subpath)

    # Некорректный путь возвращается как HTTP 400 в JSON-формате.
    if target is None:
        return {
            "status": "error",
            "message": "Invalid path"
        }, 400

    # Для каталога используется rmdir: удаляется только пустой каталог.
    if target.is_dir():
        # Ошибка удаления каталога обрабатывается отдельно, чтобы различить причины.
        try:
            target.rmdir()
            # Удаление пустой папки.

            log_yellow(f"Folder removed: {name}")

        # OSError содержит системный код errno и текст причины отказа.
        except OSError as e:
            log_red(f"Delete failed for '{name}' ({target}): {e}")

            # errno 39 соответствует непустому каталогу в используемом окружении.
            if e.errno == 39:
                return {
                    "status": "error",
                    "message": "Folder is not empty"
                }, 400

            # Остальные ошибки удаления каталога возвращаются клиенту как HTTP 400.
            return {
                "status": "error",
                "message": str(e)
            }, 400

    # Для обычного файла удаление выполняется через unlink().
    elif target.is_file():
        # Удаляем файл по проверенному абсолютному пути.
        try:
            target.unlink()

            log_yellow(f"File removed: {name}")

    # Ошибки удаления файла журналируются и возвращаются как HTTP 500.
        except Exception as e:
            log_red(f"Failed to remove file {name}: {e}")

            return {
                "status": "error",
                "message": str(e)
            }, 500

    # Если объект не существует либо не является обычным файлом/каталогом — HTTP 404.
    else:
        return {
            "status": "error",
            "message": "File or folder not found"
        }, 404

    # Успешные операции возвращают единый JSON-статус.
    return {"status": "ok"}


# ------------------------------------------------------------------
# Create directory
# ------------------------------------------------------------------

# POST /mkdir/ и /mkdir/<subpath>: создаёт каталог в корне или внутри указанной папки.
@app.route("/mkdir/", defaults={"subpath": ""}, methods=["POST"])
@app.route("/mkdir/<path:subpath>", methods=["POST"])
    # Имя каталога берётся из form-поля dirname и проходит очистку.
def mkdir(subpath):

    # Пустая строка по умолчанию позволяет корректно обработать отсутствующее поле.
    dirname = smart_filename(
        request.form.get("dirname", "")
    )

    # После очистки имя должно содержать хотя бы один допустимый символ.
    if not dirname:
        return {
            "status": "error",
            "message": "Invalid folder name"
        }, 400

    # Формируем полный путь нового каталога относительно указанной папки.
    target = safe_path(
        os.path.join(subpath, dirname),
        fallback=False
    )

    # За пределы TARGET_PATH создавать каталоги запрещено.
    if target is None:
        return {
            "status": "error",
            "message": "Invalid folder path"
        }, 400

    # exist_ok=True позволяет не считать уже существующий каталог ошибкой.
    try:
        # Создаём всю цепочку отсутствующих родительских каталогов.
        os.makedirs(target, exist_ok=True)

        # Фиксируем успешное создание в журнале.
        log_green(f"Folder created: {dirname}")

    # Ошибки файловой системы журналируются и возвращаются клиенту с HTTP 500.
    except Exception as e:
        log_red(f"Failed to create folder {dirname}: {e}")

        return {
            "status": "error",
            "message": str(e)
        }, 500

    # JSON-ответ об успешном создании.
    return {"status": "ok"}


# ------------------------------------------------------------------
# API list
# ------------------------------------------------------------------

# GET /api/list: JSON-версия списка папок и архивов для клиентского интерфейса.
@app.route("/api/list")
def api_list():

    # Путь передаётся query-параметром так же, как для главной страницы.
    rel_path = request.args.get("path", "").strip("/")

    try:
        # Используется общий helper, поэтому фильтрация и сортировка совпадают с HTML-страницей.
        folders, files, parent = list_directory(rel_path)

    # Ошибка чтения каталога оформляется JSON-ответом с HTTP 500.
    except Exception as e:
        return {
            "status": "error",
            "message": str(e)
        }, 500

    # Отдаём текущий путь, родителя, список папок и список архивов.
    return {
        "status": "ok",
        "current_path": rel_path,
        "parent": parent,
        "folders": folders,
        "files": files
    }


# ------------------------------------------------------------------
# Move
# ------------------------------------------------------------------

# POST /move: перемещает файл или папку в существующий каталог назначения.
@app.route("/move", methods=["POST"])
    # source — относительный путь исходного объекта; destination — относительный путь папки.
def move():

    # Данные формы читаются из POST-запроса.
    source = request.form.get("source")
    destination = request.form.get("destination")

    # Оба поля обязательны; пустой destination допустим и обозначает корень.
    if not source or destination is None:
        return {
            "status": "error",
            "message": "Invalid request"
        }, 400

    # Оба пути переводятся в Path только после проверки, что они внутри TARGET_PATH.
    source_path = fs_path(source)
    dest_dir = fs_path(destination)

    # Если любой путь некорректен, операция прекращается.
    if source_path is None or dest_dir is None:
        return {
            "status": "error",
            "message": "Invalid path"
        }, 400

    # Исходный объект должен существовать до начала перемещения.
    if not source_path.exists():
        return {
            "status": "error",
            "message": "Source not found"
        }, 404

    # Назначение должно быть существующим каталогом.
    if not dest_dir.is_dir():
        return {
            "status": "error",
            "message": "Destination invalid"
        }, 400

    # Нельзя переместить объект в сам каталог-источник.
    if source_path.resolve() == dest_dir.resolve():
        return {
            "status": "error",
            "message": "Cannot move into itself"
        }, 400

    # Для каталогов дополнительно запрещаем перемещение внутрь собственного потомка.
    if source_path.is_dir():
        try:
            # relative_to завершается успешно, если destination находится внутри source.
            dest_dir.resolve().relative_to(source_path.resolve())

            return {
                "status": "error",
                "message": "Cannot move into its subfolder"
            }, 400

        # ValueError означает, что каталог назначения не является потомком источника.
        except ValueError:
            pass

    # Итоговое имя сохраняется; меняется только родительский каталог.
    target_path = dest_dir / source_path.name

    # Существующий объект с таким именем не перезаписывается.
    if target_path.exists():
        return {
            "status": "error",
            "message": "Already exists"
        }, 400

    # Перемещение выполняет shutil; оно работает и с файлами, и с каталогами.
    try:
        # Передаём исходный и целевой пути как строки.
        shutil.move(
            str(source_path),
            str(target_path)
        )

        # Записываем факт успешного перемещения.
        log(f"Moved: {source}")

    # Любая ошибка перемещения журналируется; клиент получает общий HTTP 500.
    except Exception as e:
        log_red(f"Move failed: {e}")

        return {
            "status": "error",
            "message": "Failed to move file or folder"
        }, 500

    # Успешное завершение операции.
    return {"status": "ok"}


# ------------------------------------------------------------------
# Folder list
# ------------------------------------------------------------------

# GET /api/folders: возвращает все каталоги внутри TARGET_PATH для выбора назначения.
@app.route("/api/folders")
def api_folders():

    # Path корневого каталога используется для вычисления относительных имён.
    base = Path(TARGET_PATH)

    # Пустая строка представляет корень; rglob рекурсивно обходит вложенные объекты.
    folders = [""] + [
        # Клиенту возвращаются относительные пути, а не абсолютные пути системы.
        str(path.relative_to(base))
        # В список включаются только каталоги.
        for path in base.rglob("*")
        if path.is_dir()
    ]

    # Сортируем пути для стабильного отображения в интерфейсе.
    folders.sort(key=lambda value: value.lower())

    # JSON-ответ со списком доступных каталогов.
    return {
        "status": "ok",
        "folders": folders
    }


# ------------------------------------------------------------------
# Rename
# ------------------------------------------------------------------

# POST /rename: переименовывает файл или каталог, не меняя его родительскую папку.
@app.route("/rename", methods=["POST"])
    # Ожидает source (относительный путь объекта) и new_name (новое имя).
def rename():

    # Получаем поля формы.
    source = request.form.get("source")
    new_name = request.form.get("new_name")

    # Без обоих значений операция не имеет достаточных данных.
    if not source or not new_name:
        return {
            "status": "error",
            "message": "Invalid request"
        }, 400

    # Исходный путь проверяется на принадлежность целевому хранилищу.
    source_path = fs_path(source)

    # Путь за пределами хранилища или некорректный путь отклоняется.
    if source_path is None:
        return {
            "status": "error",
            "message": "Invalid path"
        }, 400

    # Новое имя проходит ту же очистку, что и имя создаваемого каталога.
    new_name = smart_filename(new_name)

    # После очистки должно остаться непустое имя.
    if not new_name:
        return {
            "status": "error",
            "message": "Invalid name"
        }, 400

    # Новое имя размещается рядом с исходным объектом.
    target_path = source_path.parent / new_name

    # Проверяем существование исходного объекта до переименования.
    if not source_path.exists():
        return {
            "status": "error",
            "message": "Source not found"
        }, 404

    # Не допускаем перезапись уже существующего объекта.
    if target_path.exists():
        return {
            "status": "error",
            "message": "Already exists"
        }, 400

    # pathlib.Path.rename выполняет переименование в пределах файловой системы.
    try:
        # Меняем только имя/путь объекта.
        source_path.rename(target_path)

        # Журналируем старое и новое имя.
        log(f"Renamed: {source_path.name} -> {new_name}")

    # Ошибка переименования журналируется и преобразуется в HTTP 500.
    except Exception as e:
        log_red(f"Rename failed: {e}")

        return {
            "status": "error",
            "message": "Failed to rename file or folder"
        }, 500

    # JSON-ответ при успешном переименовании.
    return {"status": "ok"}


# ------------------------------------------------------------------
# Download
# ------------------------------------------------------------------

# GET /download/<subpath>: отдаёт разрешённый архив как вложение HTTP-ответа.
@app.route("/download/<path:subpath>")
    # Путь из URL проходит проверку корня хранилища.
def download(subpath):

    # fs_path возвращает Path либо None для недопустимого пути.
    target = fs_path(subpath)

    # Недопустимые пути отклоняются до обращения к файловой системе.
    if target is None:
        return {
            "status": "error",
            "message": "Invalid path"
        }, 400

    # Для скачивания требуется существующий обычный файл.
    if not target.is_file():
        return {
            "status": "error",
            "message": "File not found"
        }, 404

    # Временные/частичные файлы скачивать нельзя.
    if target.name.endswith(EXCLUDED_SUFFIXES):
        return {
            "status": "error",
            "message": "Invalid file"
        }, 400

    # Разрешаем только архивы заданных форматов.
    if not target.name.endswith(VALID_SUFFIXES):
        return {
            "status": "error",
            "message": "Invalid file"
        }, 400

    # send_file передаёт файл браузеру как вложение, а не отображает его содержимое.
    return send_file(
        str(target),
        # Заголовок Content-Disposition предлагает сохранить файл локально.
        as_attachment=True,
        # Имя загрузки совпадает с исходным именем архива.
        download_name=target.name
    )


# ------------------------------------------------------------------
# Main
# ------------------------------------------------------------------

# Точка входа: сервер запускается только при прямом запуске этого Python-файла.
if __name__ == "__main__":

    # Сообщаем в журнале о запуске веб-интерфейса.
    log_green("Starting Backup Manager")

    # Диагностика параметров сетевого прослушивания и каталога хранилища.
    log_debug("Running on port 8899")
    log_debug(f"Target directory: {TARGET_PATH}")

    # Настройки логирования Werkzeug/Flask CLI для более компактного вывода.
    import logging
    import flask.cli

    # Снижаем уровень логов HTTP-сервера до ERROR, скрывая обычные запросы.
    logging.getLogger("werkzeug").setLevel(logging.ERROR)

    # Отключаем стандартный баннер Flask CLI.
    flask.cli.show_server_banner = (
        lambda *args, **kwargs: None
    )

    # Запускаем встроенный Flask-сервер: доступен на всех интерфейсах, порт 8899.
    app.run(
        # 0.0.0.0 означает прослушивание на всех сетевых интерфейсах контейнера/хоста.
        host="0.0.0.0",
        # Фиксированный порт веб-интерфейса файлового менеджера.
        port=8899,
        # Автоматический перезапуск процесса при изменении файлов отключён.
        use_reloader=False
    )
