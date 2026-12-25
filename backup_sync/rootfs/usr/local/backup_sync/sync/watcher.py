# Назначение: отслеживание появления новых файлов резервных копий в SOURCE_DIR.
# Watcher не копирует архивы сам — он добавляет событие watch в очередь для copier.sh.
#!/usr/bin/env python3

# os — чтение RUNTIME_DIR; sys — импорт/завершение; Path — файловые пути.
import os
import sys
from pathlib import Path

# Добавляем корень проекта в путь поиска модулей, чтобы импортировать core.logger.
BASE = Path(__file__).resolve().parent.parent
sys.path.append(str(BASE))

# time нужен для периодического ожидания в основном цикле.
import time
# Observer реализует наблюдение за файловой системой.
from watchdog.observers import Observer
# FileSystemEventHandler — базовый класс обработчика событий watchdog.
from watchdog.events import FileSystemEventHandler

# Общие функции журналирования проекта.
from core.logger import (
    log_debug,
    log,
    log_green,
    log_yellow,
    log_red,
)

# Загружаем runtime.env в словарь env.
env = {}
# Формируем путь к файлу конфигурации из переменной окружения контейнера.
env_path = Path(os.environ["RUNTIME_DIR"]) / "runtime.env"

# Без конфигурации watcher не может определить каталог наблюдения и очередь.
if not env_path.exists():
    log_red(f"runtime.env missing", flush=True)
    sys.exit(1)

# Читаем параметры конфигурации построчно.
with env_path.open() as f:
# Обрабатываем каждую строку runtime.env.
    for line in f:
# Убираем пробелы и перевод строки по краям.
        line = line.strip()

# Игнорируем пустые строки и записи без разделителя '='.
        if not line or "=" not in line:
            continue

# Разделяем ключ и значение по первому '='.
        k, v = line.split("=", 1)
        env[k] = v.strip().strip("'").strip('"')

# Каталог, за которым наблюдаем; DEBUG_FLAG читается из конфигурации; QUEUE_FILE — общая очередь.
SOURCE_DIR = Path(env.get("SOURCE_DIR", ""))
DEBUG_FLAG = Path(env.get("DEBUG_FLAG", ""))
QUEUE_FILE = Path(env.get("QUEUE_FILE", ""))

# Обработчик файловых событий.
# ---------------------------------------------------------
# handler
# ---------------------------------------------------------
# Разрешённые расширения резервных архивов.
VALID_SUFFIXES = (".tar", ".tar.gz")

# Собственный обработчик события создания файла, встроенный в механизм watchdog.
class BackupHandler(FileSystemEventHandler):

# on_created вызывается библиотекой при обнаружении нового файлового объекта.
    def on_created(self, event):

# Каталоги не являются архивами — событие для них игнорируется.
        if event.is_directory:
            return

# Преобразуем путь события в Path для проверки имени и существования.
        path = Path(event.src_path)

# Фильтруем события: в очередь попадают только .tar и .tar.gz.
        if not path.name.endswith(VALID_SUFFIXES):
            return

# Повторно проверяем существование пути на момент обработки события.
        if not path.exists():
            return

# Запись события в очередь обёрнута в try, чтобы отдельно обработать сбой доступа/записи.
        try:
# Открываем очередь в режиме добавления, не затрагивая существующие элементы.
            with QUEUE_FILE.open("a") as q:
# Префикс watch отличает событие наблюдателя от записей initial сканера.
                q.write("watch\t" + str(path) + "\n")

# Диагностически фиксируем имя поставленного в очередь архива.
            log_debug(f"queued: {path.name}")

# Ошибка записи считается фатальной для watcher: выводим причину и завершаем процесс.
        except Exception as e:
            print(f"[watcher] fatal: {e}", flush=True)
            sys.exit(1)


# Точка входа и запуск наблюдателя.
# ---------------------------------------------------------
# main
# ---------------------------------------------------------

# main запускает наблюдение и возвращает 1, если исходный каталог отсутствует.
def main():

# Диагностическое сообщение о старте.
    log_debug("boot")
# Выводим каталог, за которым будет вестись наблюдение.
    log_debug(f"watch dir={SOURCE_DIR}")
# Выводим расположение общей очереди.
    log_debug(f"queue={QUEUE_FILE}")

# Проверяем наличие каталога до регистрации наблюдателя.
    if not SOURCE_DIR.exists():
# Понятное сообщение об отсутствующем каталоге.
        print("[watcher] backup directory missing", flush=True)
        return 1

# Создаём Observer — фоновый механизм получения файловых событий.
    observer = Observer()
# Регистрируем BackupHandler для SOURCE_DIR; recursive=False означает только верхний уровень каталога.
    observer.schedule(BackupHandler(), str(SOURCE_DIR), recursive=False)
# Запускаем наблюдение.
    observer.start()

# Фиксируем успешный запуск observer.
    log_debug("started")

# Основной поток остаётся активным, пока процесс не остановлен.
    try:
# Бесконечный цикл поддерживает жизнь процесса watchdog.
        while True:
# Длительная пауза снижает активность основного потока; события обрабатываются Observer.
            time.sleep(60)
# Ctrl+C переводит выполнение к штатной остановке в finally.
    except KeyboardInterrupt:
        pass
# Останавливаем observer и дожидаемся завершения его потока.
    finally:
# Посылаем сигнал остановки наблюдателю.
        observer.stop()
# join ожидает завершения внутреннего потока watchdog.
        observer.join()


# Запуск main только при прямом запуске watcher.py.
if __name__ == "__main__":
# Передаём код возврата main операционной системе.
    sys.exit(main())
