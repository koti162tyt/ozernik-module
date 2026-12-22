"""
Синхронизация бэкапов Озерника с внешним хранилищем Collibri.

Использует переиспользуемые `storage_client.py` и `storage_backup.py`
из репозитория collibri-storage (лежат рядом). Что делает:

  * выгрузка архива после бэкапа (`upload_archive`);
  * список архивов в хранилище (`list_archives`);
  * восстановление по явной команде через маркер `RESTORE_MARKER`:
    команда записывает маркер и просит перезапуск, а на старте процесса
    файлы раскладываются на места до подключения бота к Discord;
  * авто-восстановление при старте, если локальной базы нет (свежий
    контейнер на Render): берётся последний архив.

Модуль ничего не знает о ботах и когах — только файлы по путям из
модуля backup.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

# Префикс файлов Озерника в репозитории хранилища и папка архивов.
PREFIX = "ozernik"
FOLDER = "backups"

# Сколько последних архивов держать в хранилище.
KEEP = 7

# Код выхода для перезапуска под панелью (его читает runner).
EXIT_RESTART = 75

# Файл-маркер запроса восстановления: кладём рядом с базой, живёт на диске.
RESTORE_MARKER = ".restore_request"

# Сколько ждать, пока модуль-хранилище поднимется после нашего старта.
STARTUP_WAIT = float(os.getenv("OZERNIK_STORAGE_WAIT") or 45)


def log(message: str) -> None:
    print(f"[storage] {message}", flush=True)


def root_dir() -> Path:
    """Корень модуля Озерник (там, где database.db и backups/)."""
    return Path(__file__).resolve().parent


# ============================================================
# ХРАНИЛИЩЕ
# ============================================================
def _store():
    """Клиент архивов: через шину, с префиксом Озерника."""
    from link import Link
    from storage_backup import BackupStore

    return BackupStore(Link(), prefix=PREFIX, folder=FOLDER, keep=KEEP)


def _allowed_files() -> list[str]:
    """Какие файлы разрешено распаковывать из архива.

    Берём ровно тот список, который Озерник кладёт в архив: случайный или
    подменённый архив не сможет записать что-то поверх токенов.
    """
    from modules.backup.backup import PLAIN_FILES, SQLITE_FILES

    return list(SQLITE_FILES) + list(PLAIN_FILES)


def _storage_available() -> bool:
    """Есть ли шанс достучаться до панели (шина настроена)."""
    return storage_configured()


def storage_configured() -> bool:
    """Настроена ли шина: без PANEL_URL и токена хранилище недоступно."""
    return bool((os.getenv("PANEL_URL") or "").strip()
                and (os.getenv("PANEL_INTERNAL_TOKEN") or "").strip())


# ============================================================
# ВЫГРУЗКА
# ============================================================
def upload_archive(archive: Path, reason: str = "") -> str:
    """Выгружает архив в хранилище. Возвращает текст для ответа."""
    archive = Path(archive)
    try:
        data = archive.read_bytes()
        message = f"backup ozernik ({reason})" if reason else None
        result = _store().upload(archive.name, data, message=message)
        return (
            f"Выгружен в хранилище: `{archive.name}` "
            f"({result.get('size', len(data))} байт)"
        )
    except Exception as e:  # noqa: BLE001
        # Хранилище не должно ломать сам бэкап.
        log(f"не удалось выгрузить {archive.name}: {type(e).__name__}: {e}")
        return f"Хранилище недоступно: {type(e).__name__}: {e}"


def list_archives() -> list[dict]:
    """Архивы Озерника в хранилище, от старых к новым."""
    return _store().list()


# ============================================================
# ВОССТАНОВЛЕНИЕ
# ============================================================
def _read_marker() -> dict | None:
    try:
        raw = (root_dir() / RESTORE_MARKER).read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def request_restore(name: str | None = None) -> None:
    """Записывает маркер восстановления. Сработает при следующем старте."""
    path = root_dir() / RESTORE_MARKER
    payload = {"name": (name or "").strip() or None, "requested_at": int(time.time())}
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def clear_restore_request() -> None:
    try:
        (root_dir() / RESTORE_MARKER).unlink(missing_ok=True)
    except OSError:
        pass


def restore_archive(name: str | None = None, root: Path | None = None,
                    allowed: list[str] | None = None) -> str:
    """Скачивает архив из хранилища и раскладывает файлы на места."""
    root = Path(root) if root else root_dir()
    store = _store()

    if name:
        data = store.download(name)
        chosen = Path(name).name
    else:
        got = store.download_latest()
        if got is None:
            return "в хранилище нет архивов"
        chosen, data = got

    extracted = store.extract(data, root, allowed=allowed or _allowed_files())
    if not extracted:
        return f"архив `{chosen}` не содержит известных файлов"
    return f"восстановлено из `{chosen}`: {', '.join(extracted)}"


def startup_restore(root: Path | None = None, wait: float | None = None) -> str | None:
    """Восстановление при старте процесса, до подключения бота.

    Срабатывает, если:
      * есть маркер запроса восстановления (команда /restore_storage);
      * локальной базы database.db нет (свежий контейнер после деплоя).

    Ждёт подъёма модуля-хранилища до `wait` секунд. Возвращает текст или
    None, если ничего не делалось. Никогда не бросает исключений.
    """
    root = Path(root) if root else root_dir()

    marker = _read_marker()
    if marker is None and (root / "database.db").exists():
        return None

    if not _storage_available():
        log("шина не настроена — восстановление при старте пропущено")
        return None

    # Список файлов берём из модуля backup до ожидания: если его нельзя
    # импортировать (нет токенов и т.п.), ждать хранилище бессмысленно.
    try:
        allowed = _allowed_files()
    except Exception as e:  # noqa: BLE001
        log(f"восстановление недоступно: список файлов не получен — {e}")
        return None

    # Если в конфигурации панели хранилища нет вовсе — ждать нечего.
    try:
        from link import Link

        peers = {peer.get("key") for peer in Link().peers()}
        if "collibri-storage" not in peers:
            log("модуль collibri-storage не объявлен в панели — восстановление пропущено")
            return None
    except Exception:  # noqa: BLE001
        # Панель ещё не ответила — это нормально, переходим к ожиданию.
        pass

    wait = STARTUP_WAIT if wait is None else wait
    deadline = time.monotonic() + wait
    last_error: Exception | None = None

    name = marker.get("name") if marker else None

    while True:
        try:
            message = restore_archive(name, root=root, allowed=allowed)
            clear_restore_request()
            log(message)
            return message
        except Exception as e:  # noqa: BLE001
            last_error = e
            if time.monotonic() >= deadline:
                break
            time.sleep(1.0)

    # Маркер убираем в любом случае: иначе каждый старт будет висеть
    # на ожидании хранилища. Ошибка при этом остаётся в логе.
    clear_restore_request()
    log(f"восстановление не удалось: {type(last_error).__name__}: {last_error}")
    return None
