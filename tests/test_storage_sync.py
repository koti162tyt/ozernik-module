"""Хранилище Озерника: выгрузка архива, список, восстановление по маркеру."""

import io
import json
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import storage_sync


def make_zip(files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Корень модуля и хранилище-заглушка в памяти."""
    root = tmp_path / "bot"
    (root / "modules" / "backup").mkdir(parents=True)
    (root / "modules" / "karma_sistem").mkdir(parents=True)

    store = {}

    class FakeStore:
        def upload(self, name, data, message=None):
            path = storage_sync.PREFIX + "/" + storage_sync.FOLDER + "/" + name
            store[path] = data
            return {"path": path, "size": len(data), "sha256": "x"}

        def list(self):
            return [{"path": p, "size": len(d), "sha": "x"} for p, d in sorted(store.items())]

        def latest(self):
            items = self.list()
            return items[-1] if items else None

        def download(self, name):
            full = name if name.startswith(storage_sync.PREFIX + "/") else (
                storage_sync.PREFIX + "/" + storage_sync.FOLDER + "/" + name
            )
            return store[full]

        def download_latest(self):
            item = self.latest()
            if item is None:
                return None
            return Path(item["path"]).name, store[item["path"]]

        def extract(self, data, root_path, allowed=None):
            allowed = set(allowed or [])
            root_path = Path(root_path)
            out = []
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                for name in zf.namelist():
                    if allowed and name not in allowed:
                        continue
                    target = root_path / name
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(zf.read(name))
                    out.append(name)
            return out

    monkeypatch.setattr(storage_sync, "_store", lambda: FakeStore())
    monkeypatch.setattr(storage_sync, "root_dir", lambda: root)
    # Шина «настроена»: иначе startup_restore честно пропустит восстановление.
    monkeypatch.setenv("PANEL_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("PANEL_INTERNAL_TOKEN", "test")
    return SimpleNamespace(root=root, store=store)


def test_upload_archive(isolated):
    archive = isolated.root / "backups" / "backup_2026-12-19_15-00-00.zip"
    archive.parent.mkdir(parents=True, exist_ok=True)
    archive.write_bytes(make_zip({"database.db": b"db"}))

    text = storage_sync.upload_archive(archive, "тест")

    assert "Выгружен в хранилище" in text
    assert any(path.endswith(archive.name) for path in isolated.store)


def test_upload_errors_do_not_raise(isolated, monkeypatch):
    def broken():
        raise RuntimeError("нет доступа к хранилищу")

    monkeypatch.setattr(storage_sync, "_store", broken)
    archive = isolated.root / "backup_x.zip"
    archive.write_bytes(b"x")

    text = storage_sync.upload_archive(archive)

    assert "Хранилище недоступно" in text


def test_list_archives(isolated):
    assert storage_sync.list_archives() == []

    archive = isolated.root / "backup_a.zip"
    archive.write_bytes(b"a")
    isolated.store[storage_sync.PREFIX + "/backups/backup_a.zip"] = b"a"

    items = storage_sync.list_archives()
    assert len(items) == 1
    assert items[0]["path"].endswith("backup_a.zip")


def test_restore_by_marker(isolated):
    payload = make_zip({"database.db": b"restored-db"})
    isolated.store[storage_sync.PREFIX + "/backups/backup_1.zip"] = payload
    assert not (isolated.root / "database.db").exists()

    # database.db нет — восстановление при старте сработает само.
    message = storage_sync.startup_restore(wait=1)

    assert message and "восстановлено" in message
    assert (isolated.root / "database.db").read_bytes() == b"restored-db"
    # Маркер не остался.
    assert not (isolated.root / storage_sync.RESTORE_MARKER).exists()


def test_startup_restore_waits_for_marker_when_db_exists(isolated):
    isolated.root.joinpath("database.db").write_bytes(b"old")
    storage_sync.request_restore("backup_2.zip")
    isolated.store[storage_sync.PREFIX + "/backups/backup_2.zip"] = make_zip(
        {"database.db": b"new"}
    )

    message = storage_sync.startup_restore(wait=1)

    assert "восстановлено" in message
    assert (isolated.root / "database.db").read_bytes() == b"new"


def test_startup_restore_skips_without_storage(isolated, monkeypatch):
    monkeypatch.setenv("PANEL_URL", "")
    monkeypatch.setenv("PANEL_INTERNAL_TOKEN", "")

    assert storage_sync.startup_restore(wait=1) is None


def test_restore_uses_only_allowed_files(isolated):
    payload = make_zip({"database.db": b"ok", "config.json": b"secret", ".env": b"token"})
    isolated.store[storage_sync.PREFIX + "/backups/backup_3.zip"] = payload

    storage_sync.restore_archive("backup_3.zip", root=isolated.root)

    assert (isolated.root / "database.db").read_bytes() == b"ok"
    assert not (isolated.root / "config.json").exists()
    assert not (isolated.root / ".env").exists()
