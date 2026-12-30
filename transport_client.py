"""
Клиентский хелпер транспортов для соседних модулей Collibri.

Не требует зависимостей (только стандартная библиотека) и работает через
шину панели (`link.py`). Модулю-потребителю достаточно скопировать этот файл
к себе рядом с `link.py`.

    from link import Link
    from transport_client import TelegramClient, DiscordClient

    tg = TelegramClient(Link())          # ключ модуля по умолчанию collibri-tg
    tg.send(-100123, "Привет", sender="ai")

    ds = DiscordClient(Link())           # ключ по умолчанию collibri-ds
    ds.send(456, "Привет")
    ds.interaction_respond(interaction_id, content="Ответ", ephemeral=True)

Действия выполняются HTTP-вызовом через панель (`link.call`), чтобы
вернуть результат (message_id, ошибку). Для необязательных уведомлений
можно публиковать событие `telegram.send` / `discord.send` напрямую через
`Link.publish`.
"""

from __future__ import annotations

from typing import Any


class TransportError(RuntimeError):
    """Транспорт вернул ошибку или недоступен."""


class _BaseClient:
    """Общее: вызов HTTP-метода транспорта через шину."""

    module_key = ""

    def __init__(self, link, module_key: str | None = None) -> None:
        self.link = link
        if module_key:
            self.module_key = module_key

    def _call(self, path: str, method: str = "GET", body: Any = None) -> Any:
        response = self.link.call(self.module_key, path, method=method, body=body)
        if not response.ok():
            try:
                error = response.json().get("error")
            except Exception:
                error = None
            raise TransportError(
                error or f"{self.module_key} {path}: код {response.status}"
            )
        try:
            return response.json()
        except Exception as e:
            raise TransportError(
                f"{self.module_key} {path}: ответ не JSON: {response.text()[:200]}"
            ) from e


class TelegramClient(_BaseClient):
    """Вызовы Telegram-транспорта (`collibri-tg`)."""

    module_key = "collibri-tg"

    def send(
        self,
        chat_id: int,
        text: str,
        *,
        sender: str = "main",
        thread_id: int | None = None,
        reply_to: int | None = None,
        parse_mode: str | None = "HTML",
        disable_preview: bool = True,
        quote: str | None = None,
        quote_entities: list | None = None,
    ) -> dict:
        """Отправить текст. Возвращает {"ok": True, "message_id": ...}."""
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "sender": sender,
            "thread_id": thread_id,
            "reply_to": reply_to,
            "parse_mode": parse_mode,
            "disable_preview": disable_preview,
        }
        if quote is not None:
            body["quote"] = quote
        if quote_entities is not None:
            body["quote_entities"] = quote_entities
        return self._call("/send", "POST", body)

    def send_media(
        self,
        chat_id: int,
        media: str,
        *,
        kind: str = "document",
        caption: str | None = None,
        sender: str = "main",
        thread_id: int | None = None,
        reply_to: int | None = None,
        quote: str | None = None,
        quote_entities: list | None = None,
        parse_mode: str | None = "HTML",
    ) -> dict:
        """Отправить фото/видео/документ (file_id, URL или локальный путь)."""
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "media": media,
            "kind": kind,
            "caption": caption,
            "sender": sender,
            "thread_id": thread_id,
            "reply_to": reply_to,
            "parse_mode": parse_mode,
        }
        if quote is not None:
            body["quote"] = quote
        if quote_entities is not None:
            body["quote_entities"] = quote_entities
        return self._call("/send_media", "POST", body)

    def send_media_group(
        self,
        chat_id: int,
        items: list[dict],
        *,
        sender: str = "main",
        thread_id: int | None = None,
        reply_to: int | None = None,
        quote: str | None = None,
        quote_entities: list | None = None,
    ) -> dict:
        """Отправить альбом: items = [{media, kind?, caption?}]."""
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "items": items,
            "sender": sender,
            "thread_id": thread_id,
            "reply_to": reply_to,
        }
        if quote is not None:
            body["quote"] = quote
        if quote_entities is not None:
            body["quote_entities"] = quote_entities
        return self._call("/send_media_group", "POST", body)

    def edit(
        self,
        chat_id: int,
        message_id: int,
        *,
        text: str | None = None,
        caption: str | None = None,
        sender: str = "main",
        parse_mode: str | None = "HTML",
        disable_preview: bool = True,
    ) -> dict:
        """Править текст или подпись сообщения."""
        body: dict[str, Any] = {
            "chat_id": chat_id,
            "message_id": message_id,
            "sender": sender,
            "parse_mode": parse_mode,
            "disable_preview": disable_preview,
        }
        if text is not None:
            body["text"] = text
        if caption is not None:
            body["caption"] = caption
        return self._call("/edit", "POST", body)

    def forum_topic(self, chat_id: int, name: str, *, sender: str = "main") -> dict:
        """Создать тему форума. Возвращает {"ok": True, "message_thread_id": ...}."""
        return self._call("/forum_topic", "POST", {
            "chat_id": chat_id,
            "name": name,
            "sender": sender,
        })

    def chat_member(self, chat_id: int, user_id: int, *, sender: str = "main") -> dict:
        """Участник чата: status и права (getChatMember)."""
        return self._call(
            f"/chat/{int(chat_id)}/member/{int(user_id)}?sender={sender}",
        ).get("member") or {}

    def user_photos(self, user_id: int, *, sender: str = "main",
                    offset: int | None = None, limit: int | None = None) -> dict:
        """Фотографии профиля Telegram-пользователя."""
        query = f"?sender={sender}"
        if offset is not None:
            query += f"&offset={int(offset)}"
        if limit is not None:
            query += f"&limit={int(limit)}"
        return self._call(f"/user/{int(user_id)}/photos{query}")

    def get_chat(self, chat_id: int) -> dict:
        return self._call(f"/chat/{int(chat_id)}").get("chat") or {}

    def download_file(self, file_id: str, *, sender: str = "main") -> dict:
        """Скачать файл Telegram по file_id в data/ транспорта."""
        return self._call("/file", "POST", {"file_id": file_id, "sender": sender})

    def bots(self) -> list[str]:
        return self._call("/bots").get("bots") or []

    def add_bot(self, name: str, token: str) -> dict:
        """Добавить бота на ходу и запустить его поллинг."""
        return self._call("/bots", "POST", {"name": name, "token": token})

    def remove_bot(self, name: str) -> bool:
        return bool(self._call(f"/bots/{name}", "DELETE").get("ok"))

    def watch_updates(self, since: int = 0, limit: int = 100, *, bot: str | None = None) -> dict:
        """Забрать события telegram.update по курсору.

        Без bot — общий поток всех ботов (topic telegram.update).
        С bot — только этот бот (topic telegram.update.<bot>), имя
        нормализуется так же, как имена ботов.
        """
        topic = "telegram.update"
        if bot is not None:
            name = str(bot).strip().lower().replace("-", "_").replace(" ", "_")
            if name:
                topic = f"telegram.update.{name}"
        return self.link.events(since=since, topics=[topic], limit=limit)


class DiscordClient(_BaseClient):
    """Вызовы Discord-транспорта (`collibri-ds`)."""

    module_key = "collibri-ds"

    # ---------- сообщения ----------

    def send(
        self,
        channel_id: int,
        content: str | None = None,
        *,
        reply_to: int | None = None,
        embeds: list[dict] | None = None,
        components: list[dict] | None = None,
        files: list | None = None,
    ) -> dict:
        body: dict[str, Any] = {"channel_id": channel_id, "content": content}
        if reply_to is not None:
            body["reply_to"] = reply_to
        if embeds is not None:
            body["embeds"] = embeds
        if components is not None:
            body["components"] = components
        if files is not None:
            body["files"] = files
        return self._call("/send", "POST", body)

    def send_webhook(
        self,
        channel_id: int,
        content: str | None = None,
        *,
        username: str | None = None,
        avatar_url: str | None = None,
        files: list | None = None,
        embeds: list[dict] | None = None,
        components: list[dict] | None = None,
    ) -> dict:
        body: dict[str, Any] = {
            "channel_id": channel_id,
            "content": content,
            "username": username,
            "avatar_url": avatar_url,
        }
        if files is not None:
            body["files"] = files
        if embeds is not None:
            body["embeds"] = embeds
        if components is not None:
            body["components"] = components
        return self._call("/send_webhook", "POST", body)

    def edit(
        self,
        channel_id: int,
        message_id: int,
        content: str | None = None,
        *,
        embeds: list[dict] | None = None,
        components: list[dict] | None = None,
        files: list | None = None,
        webhook: bool | None = None,
        webhook_id: int | None = None,
    ) -> dict:
        body: dict[str, Any] = {
            "channel_id": channel_id,
            "message_id": message_id,
            "content": content,
        }
        if embeds is not None:
            body["embeds"] = embeds
        if components is not None:
            body["components"] = components
        if files is not None:
            body["files"] = files
        if webhook is not None:
            body["webhook"] = webhook
        if webhook_id is not None:
            body["webhook_id"] = webhook_id
        return self._call("/edit", "POST", body)

    def delete(self, channel_id: int, message_id: int, *,
               webhook: bool | None = None, webhook_id: int | None = None) -> dict:
        body: dict[str, Any] = {
            "channel_id": channel_id,
            "message_id": message_id,
        }
        if webhook is not None:
            body["webhook"] = webhook
        if webhook_id is not None:
            body["webhook_id"] = webhook_id
        return self._call("/delete", "POST", body)

    def fetch_message(self, channel_id: int, message_id: int) -> dict:
        """fetch_message: снимок сообщения (content, author, attachments...)."""
        return self._call(f"/channel/{int(channel_id)}/message/{int(message_id)}").get("message") or {}

    # ---------- гильдия и участники ----------

    def guilds(self) -> list[dict]:
        return self._call("/guilds").get("guilds") or []

    def channels(self, guild_id: int) -> list[dict]:
        return self._call(f"/channels/{int(guild_id)}").get("channels") or []

    def guild(self, guild_id: int) -> dict:
        return self._call(f"/guild/{int(guild_id)}")

    def roles(self, guild_id: int) -> list[dict]:
        return self._call(f"/guild/{int(guild_id)}/roles").get("roles") or []

    def member(self, guild_id: int, user_id: int) -> dict:
        return self._call(f"/guild/{int(guild_id)}/member/{int(user_id)}").get("member") or {}

    def members(self, guild_id: int, *, role_id: int | None = None, limit: int = 1000) -> list[dict]:
        query = f"?limit={int(limit)}"
        if role_id is not None:
            query += f"&role={int(role_id)}"
        return self._call(f"/guild/{int(guild_id)}/members{query}").get("members") or []

    def set_member_roles(
        self,
        guild_id: int,
        user_id: int,
        *,
        add: list[int] | None = None,
        remove: list[int] | None = None,
        reason: str | None = None,
    ) -> dict:
        return self._call(
            f"/guild/{int(guild_id)}/member/{int(user_id)}/roles", "POST",
            {"add": add or [], "remove": remove or [], "reason": reason},
        ).get("member") or {}

    def user(self, user_id: int) -> dict:
        return self._call(f"/user/{int(user_id)}").get("user") or {}

    # ---------- каналы, войс, вложения ----------

    def channel(self, channel_id: int) -> dict:
        return self._call(f"/channel/{int(channel_id)}")

    def voice_channels(self, guild_id: int) -> list[dict]:
        return self._call(f"/guild/{int(guild_id)}/voice_channels").get("channels") or []

    def create_channel(
        self,
        guild_id: int,
        name: str,
        *,
        type: str = "text",
        category_id: int | None = None,
        overwrites: dict | None = None,
        **options: Any,
    ) -> dict:
        body = {"guild_id": guild_id, "name": name, "type": type}
        if category_id is not None:
            body["category_id"] = category_id
        if overwrites is not None:
            body["overwrites"] = overwrites
        body.update(options)
        return self._call("/channel", "POST", body)

    def edit_channel(self, channel_id: int, **options: Any) -> dict:
        return self._call(f"/channel/{int(channel_id)}", "PATCH", options)

    def webhooks(self, channel_id: int) -> list[dict]:
        return self._call(f"/channel/{int(channel_id)}/webhooks").get("webhooks") or []

    def send_webhook_by_id(self, webhook_id: int, content: str | None = None,
                           *, username: str | None = None, avatar_url: str | None = None,
                           embeds: list[dict] | None = None,
                           components: list[dict] | None = None) -> dict:
        body: dict[str, Any] = {"content": content}
        if username:
            body["username"] = username
        if avatar_url:
            body["avatar_url"] = avatar_url
        if embeds is not None:
            body["embeds"] = embeds
        if components is not None:
            body["components"] = components
        return self._call(f"/webhook/{int(webhook_id)}", "POST", body)

    def download_attachment(self, attachment_id: int) -> dict:
        return self._call(f"/attachment/{int(attachment_id)}")

    # ---------- интеракции ----------

    def interaction_respond(self, interaction_id: int | str, **body: Any) -> dict:
        return self._call(f"/interaction/{interaction_id}/respond", "POST", body)

    def interaction_defer(self, interaction_id: int | str, *, ephemeral: bool = False,
                          thinking: bool = False) -> dict:
        return self._call(f"/interaction/{interaction_id}/defer", "POST", {
            "ephemeral": ephemeral, "thinking": thinking,
        })

    def interaction_edit_message(self, interaction_id: int | str, **body: Any) -> dict:
        return self._call(f"/interaction/{interaction_id}/edit-response", "POST", body)

    def interaction_followup(self, interaction_id: int | str, **body: Any) -> dict:
        return self._call(f"/interaction/{interaction_id}/followup", "POST", body)

    def interaction_edit_original(self, interaction_id: int | str, **body: Any) -> dict:
        return self._call(f"/interaction/{interaction_id}/edit-original", "POST", body)

    def interaction_delete_original(self, interaction_id: int | str) -> dict:
        return self._call(f"/interaction/{interaction_id}/delete-original", "POST", {})

    def interaction_modal(self, interaction_id: int | str, modal: dict) -> dict:
        return self._call(f"/interaction/{interaction_id}/modal", "POST", {"modal": modal})

    def interaction_autocomplete(self, interaction_id: int | str, choices: list[dict]) -> dict:
        return self._call(f"/interaction/{interaction_id}/autocomplete", "POST", {
            "choices": choices,
        })

    def interaction_original(self, interaction_id: int | str) -> dict:
        return self._call(f"/interaction/{interaction_id}/original").get("message") or {}

    # ---------- команды ----------

    def register_commands(self, commands: list[dict], *, guild_id: int | None = None,
                          replace: bool = True, sync: bool = True) -> dict:
        return self._call("/commands", "POST", {
            "commands": commands,
            "guild_id": guild_id,
            "replace": replace,
            "sync": sync,
        })

    def remove_command(self, name: str, *, guild_id: int | None = None,
                       sync: bool = True) -> dict:
        query = f"?guild_id={guild_id}" if guild_id is not None else ""
        return self._call(f"/commands/{name}{query}", "DELETE")

    def clear_commands(self, *, guild_id: int | None = None, sync: bool = True) -> dict:
        query = f"?guild_id={guild_id}" if guild_id is not None else ""
        return self._call(f"/commands{query}", "DELETE")

    def sync_commands(self, *, guild_id: int | None = None) -> dict:
        return self._call("/commands/sync", "POST", {"guild_id": guild_id})

    def list_commands(self, *, guild_id: int | None = None) -> list[dict]:
        query = f"?guild_id={guild_id}" if guild_id is not None else ""
        return self._call(f"/commands{query}").get("commands") or []

    # ---------- события ----------

    def watch_updates(self, since: int = 0, limit: int = 100) -> dict:
        """Забрать события discord.update по курсору."""
        return self.link.events(since=since, topics=["discord.update"], limit=limit)

    def watch_interactions(self, since: int = 0, limit: int = 100) -> dict:
        """Забрать события discord.interaction по курсору."""
        return self.link.events(since=since, topics=["discord.interaction"], limit=limit)
