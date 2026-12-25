# Модуль реализует простой консольный логгер с ANSI-цветами и временными метками.
# os импортирован в исходнике, но в приведённой реализации не используется.
import os
# datetime формирует временную метку для каждой записи.
from datetime import datetime

class Logger:
    # Класс инкапсулирует настройки вывода и методы сообщений разных цветов.
    # ANSI-коды управления цветом терминала: RESET сбрасывает предыдущий цвет.
    RESET   = "\033[0m"
    WHITE   = "\033[37m"
    GREEN   = "\033[32m"
    YELLOW  = "\033[33m"
    RED     = "\033[31m"
    BLUE    = "\033[34m"
    MAGENTA = "\033[35m"

    def __init__(self, name=None, show_timestamp=True, timestamp_format="%H:%M:%S"):
        # name сохраняется как атрибут экземпляра; в текущих методах вывода он не используется.
        # show_timestamp включает/отключает префикс времени.
        # timestamp_format задаёт формат strftime, по умолчанию часы:минуты:секунды.
        self.name = name  # Сохраняем но не используем
        # Сохраняем настройки временной метки для последующих вызовов.
        self.show_timestamp = show_timestamp
        self.timestamp_format = timestamp_format

    def _get_timestamp(self):
        # Возвращает цветной префикс времени либо пустую строку, если он отключён.
        # Временная метка формируется только при включённой настройке.
        if self.show_timestamp:
            timestamp = datetime.now().strftime(self.timestamp_format)
            return f"{self.WHITE}[{timestamp}]{self.RESET} "
        return ""

    def _print(self, color, msg):
        # Внутренний общий метод цветного вывода: принимает ANSI-код и текст сообщения.
        # Печать сообщения с цветным текстом и белым таймштампом
        # Получаем префикс времени; цвет сообщения применяется отдельно от него.
        timestamp = self._get_timestamp()
        print(f"{timestamp}{color}{msg}{self.RESET}", flush=True)

    def log(self, msg):
        # Выводит обычное сообщение без цветового оформления текста.
        # Обычное сообщение без цвета
        timestamp = self._get_timestamp()
        print(f"{timestamp}{msg}", flush=True)

    def green(self, msg):
        # Публичные методы ниже выбирают цвет и делегируют печать в _print().
        self._print(self.GREEN, msg)

    def yellow(self, msg):
        # Предупреждение или сообщение, требующее внимания.
        self._print(self.YELLOW, msg)

    def red(self, msg):
        # Ошибка или критическое сообщение.
        self._print(self.RED, msg)

    def blue(self, msg):
        # Информационное сообщение синего цвета.
        self._print(self.BLUE, msg)

    def magenta(self, msg):
        # Информационное сообщение пурпурного цвета.
        self._print(self.MAGENTA, msg)

# Фабричная функция для получения экземпляра Logger.
# Параметр name принимается, но текущая реализация не передаёт его в конструктор.
def get_logger(name=None):
    # Возвращаем новый экземпляр с настройками по умолчанию.
    return Logger()

# Готовый глобальный экземпляр логгера для модулей, которым не нужна фабрика.
logger = Logger()
