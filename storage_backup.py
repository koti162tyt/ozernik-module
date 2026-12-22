"""
Хранилище архивов модуля: выгрузка с ротацией и безопасное восстановление.

Общий код для любых модулей Collibri, которым нужны бэкапы во внешнем
хранилище (`collibri-storage`). Модуль не зависит от Озерника: достаточно
скопировать `storage_client.py` и этот файл рядом с `link.py`.

    from link import Link
    from storage_backup import BackupStore

    store = BackupStore(Link(), prefix="ozernik", keep=7)

    store.upload("backup_2026-12-19_15-00-00.zip", archive_bytes)
    latest = store.latest()                 # {"path", "size", "sha"}
    name, data = store.download_latest()    # (имя архива, байты)
    store.extract(data, root_dir)           # распаковать в корень модуля

Префикс (`prefix`) изолирует файлы модуля в репозитории хранилища: пути
получаются `ozernik/backups/...`. Ротация (`keep`) оставляет последние N
архивов, старые удаляет.
"""

from __future__ import annotations

import io
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable

from storage_client import StorageClient, StorageClientError

DEFAULT_FOLDER = "backups"
DEFAULT_KEEP = 7


class BackupStoreError(RuntimeError):
    """Архив не удалось разобрать или восстановить."""


class BackupStore:
    """Архивы модуля в хранилище: выгрузка, список, ротация, восстановление."""

    def __init__(
        self,
        link,
        prefix: str = "",
        folder: str = DEFAULT_FOLDER,
        keep: int = DEFAULT_KEEP,
        timeout: float = 120.0,
    ) -> None:
        self.storage = StorageClient(link, prefix=prefix, timeout=timeout)
        self.folder = (folder or "").strip("/")
        self.keep = max(1, int(keep))

    # ---------- пути ----------

    def path(self, name: str) -> str:
        """Путь архива в хранилище: <folder>/<name>."""
        clean = (name or "").strip().lstrip("/")
        if self.folder:
            return f"{self.folder}/{clean}" if clean else self.folder
        return clean

    # ---------- выгрузка и ротация ----------

    def upload(
        self,
        filename: str,
        data: bytes,
        *,
        message: str | None = None,
    ) -> dict:
        """Кладёт архив и подчищает старые. Возвращает ответ хранилища."""
        result = self.storage.upload(
            self.path(filename),
            data,
            message=message or f"backup {filename}",
        )
        self.prune()
        return result

    def list(self) -> list[dict]:
        """Архивы под папкой модуля, от старых к новым (по имени)."""
        prefix = (self.folder + "/") if self.folder else ""
        files = self.storage.files(prefix)
        return sorted(files, key=lambda item: item.get("path") or "")

    def latest(self) -> dict | None:
        """Последний архив или None."""
        items = self.list()
        return items[-1] if items else None

    def download(self, name: str) -> bytes:
        """Скачивает архив по имени или полному пути. Проверяет sha256."""
        return self.storage.download(self.path(name))

    def download_latest(self) -> tuple[str, bytes] | None:
        """Последний архив: (имя файла, байты) или None, если архива нет."""
        item = self.latest()
        if item is None:
            return None
        full = item.get("path") or self.path(item.get("name") or "")
        data = self.storage.download(full)
        return PurePosixPath(full).name, data

    def prune(self) -> list[str]:
        """Удаляет старые архивы, оставляя последние keep. Возвращает удалённые."""
        items = self.list()
        extra = items[: max(0, len(items) - self.keep)]
        removed: list[str] = []
        for item in extra:
            path = item.get("path")
            if not path:
                continue
            try:
                self.storage.delete(path)
                removed.append(path)
            except StorageClientError:
                pass
        return removed

    # ---------- восстановление ----------

    def extract(
        self,
        data: bytes,
        root: Path,
        allowed: Iterable[str] | None = None,
    ) -> list[str]:
        """Распаковывает архив в корень модуля безопасно.

        Каждый путь проверяется: без абсолютных путей, без «..», итоговый
        файл обязан оказаться внутри root. `allowed` — необязательный
        список имён, которые разрешено распаковывать (остальные пропускаются).
        Возвращает список распакованных файлов.
        """
        root = Path(root).resolve()
        allowed_set = {str(PurePosixPath(a)) for a in allowed} if allowed else None
        extracted: list[str] = []

        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except zipfile.BadZipFile as e:
            raise BackupStoreError(f"архив не zip: {e}") from e

        with archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue

                name = info.filename.replace("\\", "/")
                posix = PurePosixPath(name)

                if posix.is_absolute() or ".." in posix.parts:
                    raise BackupStoreError(f"недопустимый путь в архиве: {name}")
                if not posix.parts:
                    continue
                if allowed_set is not None and str(posix) not in allowed_set:
                    continue

                target = (root / posix).resolve()
                if target != root and root not in target.parents:
                    raise BackupStoreError(f"путь выходит за корень: {name}")

                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info))
                extracted.append(str(posix))

        return extracted
