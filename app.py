"""
Точка входа модуля для панели-раннера (vrng-bot) — и автономного запуска.

Почему отдельный файл, а не bot.py: у панели и у самостоятельного запуска
разные обязанности.

  * Под панелью порт занят ею, а health и self-ping делает она сама. Модулю
    нельзя открывать свой порт: два процесса на одном PORT — конфликт.
  * При автономном запуске (Render, VPS) порт и self-ping нужны боту, иначе
    платформа считает сервис незапущенным, а free-инстанс засыпает.

Правила панели, которые здесь соблюдаются:

  * cwd — корень репозитория, поэтому пути к `database.db` и `data.json`
    считаются от него и не зависят от места запуска панели;
  * код выхода 0 — штатное завершение (панель не воскрешает модуль),
    ненулевой — падение (панель перезапустит); подробнее в `main()`.

Запуск:
    python app.py            # автономно: health-сервер + self-ping + бот
    OZERNIK_STANDALONE=0 python app.py   # под панелью: только бот
"""

from __future__ import annotations

import asyncio
import os
import sys

# Абсолютный путь к папке модуля: панель запускает процесс с cwd = корень
# репозитория, но полагаться на это не будем — импорты должны работать всегда.
MODULE_ROOT = os.path.dirname(os.path.abspath(__file__))

if MODULE_ROOT not in sys.path:
    sys.path.insert(0, MODULE_ROOT)

# Кириллица в логах не должна зависеть от кодовой страницы консоли панели.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


# Код выхода: панель считает 0 штатным завершением, любой другой — падением.
EXIT_OK = 0
EXIT_FAILED = 1


def health_port() -> int | None:
    """
    Порт для собственного health-сервера или None, если он не нужен.

    Под панелью порт занят ею: переменная OZERNIK_HEALTH_PORT=off выключает
    сервер. Без неё берётся PORT платформы (Render) — автономный режим.
    """
    raw = (os.getenv('OZERNIK_HEALTH_PORT') or '').strip().lower()

    if raw in ('off', '0', 'false', 'no', 'нет'):
        return None

    if raw.isdigit():
        return int(raw)

    port = (os.getenv('PORT') or '').strip()

    return int(port) if port.isdigit() else None


def self_ping_enabled() -> bool:
    """Self-ping нужен только автономно: под панелью его делает панель."""
    if (os.getenv('OZERNIK_SELF_PING') or '').strip().lower() in ('0', 'false', 'no', 'off'):
        return False

    return bool(os.getenv('SELF_PING_URL') or os.getenv('RENDER_EXTERNAL_URL'))


async def run() -> int:
    """Поднять бота и дождаться завершения. Возвращает код выхода процесса."""
    # Импорт внутри функции: config.py читает .env и падает с понятной ошибкой,
    # если токенов нет, — это должно попасть в лог панели, а не в трейсбек импорта.
    from runner import BotRunner

    port = health_port()

    if port is not None:
        try:
            from bot import _start_web_server, _start_self_ping
        except ImportError as e:
            print(f'[app] health-сервер недоступен: {e}', flush=True)
        else:
            _start_web_server(port)

            if self_ping_enabled():
                _start_self_ping()

    runner = BotRunner()

    # Восстановление баз из внешнего хранилища — до подключения бота:
    # файлы ложатся на места, пока база ещё не открыта. Срабатывает по
    # маркеру (/restore_storage) или когда database.db нет (свежий контейнер).
    # Ошибка хранилища не мешает запуску бота.
    try:
        from storage_sync import startup_restore

        startup_restore()
    except Exception as error:
        print(f'[app] восстановление из хранилища пропущено: {type(error).__name__}: {error}', flush=True)

    exit_code = await runner.run_forever()

    print(f'[app] бот завершился, код {exit_code}', flush=True)

    return exit_code


def main() -> int:
    try:
        return asyncio.run(run())

    except KeyboardInterrupt:
        # Панель гасит модуль SIGINT/SIGTERM — это штатная остановка, а не падение:
        # код 0 говорит ей «не воскрешай».
        print('[app] остановлен сигналом', flush=True)
        return EXIT_OK

    except SystemExit as e:
        # Код выхода прилетел изнутри (panel.py ставит bot.exit_code и завершает
        # процесс). Его нельзя глотать: панель различает 0 и ненулевой, и от
        # этого зависит, перезапустит она модуль или нет.
        code = e.code if isinstance(e.code, int) else EXIT_OK
        print(f'[app] завершение по системному выходу, код {code}', flush=True)
        return code

    except Exception as e:
        import traceback

        print(f'[app] фатальная ошибка запуска: {type(e).__name__}: {e}', flush=True)
        print(traceback.format_exc(), flush=True)

        return EXIT_FAILED


if __name__ == '__main__':
    sys.exit(main())
