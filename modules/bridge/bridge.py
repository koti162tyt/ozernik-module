from __future__ import annotations

import html
import inspect
import os
import random
import re
import sqlite3
import asyncio
import time
import pylottie
from concurrent.futures import ProcessPoolExecutor
from collections import defaultdict
from contextlib import suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Iterable

import discord
import telegram
from discord import (
    Interaction,
    InvalidData,  # noqa
    SelectOption,
    Webhook,  # noqa
    app_commands
)
from discord.ext import commands
from discord.ui import Select, View
from telegram import Message, Update

from config import config
from link import Link
from transport_client import DiscordClient, TelegramClient, TransportError
from utilities import BridgeDatabase, DataTypes, DataWorker

data_setup = {
    'log_channel_id': 0,
    'link_cursor': None,
}

data = DataWorker('modules/bridge/data.json', setup=data_setup)

DEFAULT_AVATARS = [
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181563368378449/Red.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181563733151835/White.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181564085600512/Black.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181564542783690/Blue.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181564941111296/Brown.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181565406543984/Cyan.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181565796745277/Gray.png",
    "https://cdn.discordapp.com/attachments/1108123699309195365/1445181566233088060/Orange.png",
]


def random_avatar(user_id: int) -> str:
    r = random.Random(user_id)
    return r.choice(DEFAULT_AVATARS)


def markdown_to_html_custom(text: str) -> str:
    if not text:
        return ""

    allowed_tags = [
        "u", "s", "tg-spoiler", "blockquote"
    ]

    placeholders = {}
    for tag in allowed_tags:
        pattern = rf"<{tag}>(.*?)</{tag}>"
        for i, match in enumerate(re.findall(pattern, text, flags=re.S)):
            key = f"__{tag.upper()}_{len(placeholders)}__"
            placeholders[key] = f"<{tag}>{match}</{tag}>"
            text = text.replace(f"<{tag}>{match}</{tag}>", key, 1)

    text = html.escape(text)

    lines = text.splitlines()
    result = []

    for line in lines:
        if line.startswith(("### ", "## ", "# ")):
            content = line.lstrip("# ").strip()
            result.append(f"<b>{content}</b>")

        elif line.startswith("-# "):
            content = line[3:].strip()
            result.append(f"<i>{content}</i>")

        else:
            result.append(line)

    text = "\n".join(result)

    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"\*(.+?)\*", r"<i>\1</i>", text)
    text = re.sub(r"__(.+?)__", r"<u>\1</u>", text)
    text = re.sub(r"~~(.+?)~~", r"<s>\1</s>", text)
    text = re.sub(r"\|\|(.+?)\|\|", r"<tg-spoiler>\1</tg-spoiler>", text)
    text = re.sub(r"`(.+?)`", r"<code>\1</code>", text)
    text = text.replace('\n- ', '\n• ')

    for key, value in placeholders.items():
        text = text.replace(key, value)

    return text


def get_private_topic_mention(chat_id: int, topic_id: int) -> str:
    chat_id_str = str(chat_id)

    if chat_id_str.startswith("-100"):
        internal_id = chat_id_str[4:]
    else:
        internal_id = chat_id_str.lstrip("-")

    return f"https://t.me/c/{internal_id}/{topic_id}"


async def safe_remove(path: str):
    for _ in range(10):
        try:
            if os.path.exists(path):
                os.remove(path)
            return
        except PermissionError:
            await asyncio.sleep(0.2)

    print("Не удалось удалить файл:", path)


file_index = 0
file_lock = asyncio.Lock()


async def download_telegram_file(file_id: str, format_: str | None, sender: str = "main") -> str | None:
    """Скачивает файл Telegram через транспорт collibri-tg.

    Транспорт кладёт файл в свою data/ и возвращает путь; модули Collibri
    живут на одном хосте, поэтому путь читается напрямую.
    """
    try:
        global file_index
        unique_index = f'{file_id[-12:]}{file_index}'
        file_index += 1

        base_dir = os.path.dirname(os.path.abspath(__file__))
        temp_dir = os.path.join(base_dir, "temp")
        os.makedirs(temp_dir, exist_ok=True)

        info = await asyncio.to_thread(
            TransportBridge.get().tg.download_file, file_id, sender=sender
        )
        local_path = info.get("local_path") or info.get("file_path")
        if not local_path or not os.path.exists(local_path):
            print(f'[bridge] транспорт не отдал файл {file_id}: {info}')
            return None

        ext = format_ or (os.path.splitext(local_path)[1].lstrip('.') or 'bin')
        path = os.path.join(temp_dir, f'{unique_index}.{ext}')
        with open(local_path, 'rb') as src, open(path, 'wb') as dst:
            dst.write(src.read())

        if ext == "tgs":
            tgs_path = path
            webp_path = os.path.join(temp_dir, f'{unique_index}.webp')

            async with file_lock:
                loop = asyncio.get_running_loop()
                with ProcessPoolExecutor(max_workers=1) as executor:
                    await loop.run_in_executor(
                        executor,
                        pylottie.convertMultLottie2Webp,
                        [tgs_path],
                        [webp_path]
                    )

            await safe_remove(tgs_path)

            path = webp_path
            if os.path.exists(path):
                return path
            else:
                print("Файл не существует.")
                return None
        return path
    except Exception as e:
        print('download telegram file failed:', e)
        return None


class TransportBridge:
    """Клиенты соседних модулей Collibri (collibri-tg и collibri-ds)."""

    _instance = None

    def __init__(self):
        self.link = Link()
        self.tg = TelegramClient(self.link)
        self.ds = DiscordClient(self.link)
        self.bot_ids: dict[str, int] = {}

    @classmethod
    def get(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def tg_stats(self) -> dict:
        """Сводка collibri-tg: имена и id ботов."""
        response = self.link.call("collibri-tg", "/stats", method="GET")
        if not response.ok():
            raise TransportError(f"collibri-tg /stats: код {response.status}")
        data = response.json()
        self.bot_ids = {
            name: int(info["bot_id"])
            for name, info in (data.get("bots") or {}).items()
            if isinstance(info, dict) and info.get("bot_id")
        }
        return data


class ViewSelectForum(View):
    def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
        super().__init__(timeout=180)
        self.add_item(self.SelectForum(cog=cog, user=user, channel=channel))

    class SelectForum(Select):
        def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
            super().__init__(placeholder='Выбрать telegram форум:')
            self.cog = cog
            self.user = user
            self.channel = channel

            for forum in cog.telegram.available_forums:
                self.options.append(SelectOption(label=forum.title, value=str(forum.id)))

        async def callback(self, select_interaction: discord.Interaction):
            try:
                # Подтверждаем интеракцию сразу, иначе Discord покажет "Ошибка взаимодействия".
                if not select_interaction.response.is_done():
                    await select_interaction.response.defer(ephemeral=True)

                forum_id = int(self.values[0])

                success, mess = await self.cog.telegram.check_bots_exist(forum_id)

                if not success:
                    await select_interaction.followup.send(f'```{mess}```', ephemeral=True)
                    return

                try:
                    thread_id = await self.cog.telegram.create_forum_topic(
                        forum_id, self.channel.name
                    )
                except Exception as e:
                    await select_interaction.followup.send(
                        f'Не удалось создать тему форума: {e}', ephemeral=True
                    )
                    return

                if not thread_id:
                    await select_interaction.followup.send(
                        'Транспорт не вернул message_thread_id созданной темы.', ephemeral=True
                    )
                    return

                try:
                    self.cog.db.add_chat_link(
                        discord_channel_id=self.channel.id,
                        telegram_chat_id=forum_id,
                        telegram_topic_id=thread_id
                    )
                except sqlite3.IntegrityError:
                    await select_interaction.followup.send(
                        'Этот форум-топик уже привязан к Discord-каналу. '
                        'Удалите старую привязку через `/bridge_list_links` и попробуйте снова.',
                        ephemeral=True
                    )
                    return

                await select_interaction.followup.send(f'Мост в {self.channel.mention} зарегистрирован.')
                await select_interaction.message.delete(delay=0)

            except Exception as _e:
                try:
                    await select_interaction.followup.send(f'```{_e}```', ephemeral=True)
                except Exception:
                    await select_interaction.channel.send(f'```{_e}```')

        async def interaction_check(self, check_interaction: discord.Interaction) -> bool:
            if check_interaction.user != self.user:
                await check_interaction.response.send_message('Не вы использовали команду.', ephemeral=True)
                return False
            return True


class ViewSelectGroup(View):
    def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
        super().__init__(timeout=180)
        self.add_item(self.SelectGroup(cog=cog, user=user, channel=channel))

    class SelectGroup(Select):
        def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
            super().__init__(placeholder='Выбрать telegram группу:')
            self.cog = cog
            self.user = user
            self.channel = channel

            for group in cog.telegram.available_groups:
                self.options.append(SelectOption(label=group.title, value=str(group.id)))

        async def callback(self, select_interaction: discord.Interaction):
            try:
                # Подтверждаем интеракцию сразу, иначе Discord покажет "Ошибка взаимодействия".
                if not select_interaction.response.is_done():
                    await select_interaction.response.defer(ephemeral=True)

                group_id = int(self.values[0])

                success, mess = await self.cog.telegram.check_bots_exist(group_id, False)

                if not success:
                    await select_interaction.followup.send(f'```{mess}```', ephemeral=True)
                    return

                try:
                    self.cog.db.add_chat_link(
                        discord_channel_id=self.channel.id,
                        telegram_chat_id=group_id
                    )
                except sqlite3.IntegrityError:
                    await select_interaction.followup.send(
                        'Эта Telegram-группа уже привязана к другому Discord-каналу. '
                        'Удалите старую привязку через `/bridge_list_links` и попробуйте снова.',
                        ephemeral=True
                    )
                    return

                await select_interaction.followup.send(f'Мост в {self.channel.mention} зарегистрирован.')
                await select_interaction.message.delete(delay=0)

            except Exception as _e:
                try:
                    await select_interaction.followup.send(f'```{_e}```', ephemeral=True)
                except Exception:
                    await select_interaction.channel.send(f'```{_e}```')

        async def interaction_check(self, check_interaction: discord.Interaction) -> bool:
            if check_interaction.user != self.user:
                await check_interaction.response.send_message('Не вы использовали команду.', ephemeral=True)
                return False
            return True


class ViewSelectChannel(View):
    def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
        super().__init__(timeout=180)
        self.add_item(self.SelectChannel(cog=cog, user=user, channel=channel))

    class SelectChannel(Select):
        def __init__(self, cog: commands.Cog, user: discord.User, channel: discord.TextChannel):
            super().__init__(placeholder='Выбрать telegram группу:')
            self.cog = cog
            self.user = user
            self.channel = channel

            for tg_channel in cog.telegram.available_channels:
                self.options.append(SelectOption(label=tg_channel.title, value=str(tg_channel.id)))

        async def callback(self, select_interaction: discord.Interaction):
            try:
                # Подтверждаем интеракцию сразу, иначе Discord покажет "Ошибка взаимодействия".
                if not select_interaction.response.is_done():
                    await select_interaction.response.defer(ephemeral=True)

                tg = self.cog.telegram
                tg_channel_id = int(self.values[0])

                success, mess = await tg.check_bots_exist(tg_channel_id, False)

                if not success:
                    await select_interaction.followup.send(f'```{mess}```', ephemeral=True)
                    return

                success, mess = await tg.check_announce_linked_chat_bots_exist(tg_channel_id)

                if not success:
                    await select_interaction.followup.send(f'```{mess}```', ephemeral=True)
                    return

                try:
                    self.cog.db.add_chat_link(
                        discord_channel_id=self.channel.id,
                        telegram_chat_id=tg_channel_id
                    )
                except sqlite3.IntegrityError:
                    await select_interaction.followup.send(
                        'Этот Telegram-канал уже привязан к другому Discord-каналу. '
                        'Удалите старую привязку через `/bridge_list_links` и попробуйте снова.',
                        ephemeral=True
                    )
                    return

                await select_interaction.followup.send(f'Мост в {self.channel.mention} зарегистрирован.')
                await select_interaction.message.delete(delay=0)

            except Exception as _e:
                try:
                    await select_interaction.followup.send(f'```{_e}```', ephemeral=True)
                except Exception:
                    await select_interaction.channel.send(f'```{_e}```')

        async def interaction_check(self, check_interaction: discord.Interaction) -> bool:
            if check_interaction.user != self.user:
                await check_interaction.response.send_message('Не вы использовали команду.', ephemeral=True)
                return False
            return True


class Bridge(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.db = BridgeDatabase()
        self.telegram = Telegram(self)

    async def cog_load(self):
        try:
            await self.telegram.start()
        except Exception as e:
            print(e)

    async def cog_unload(self):
        await self.telegram.stop()

    async def send_log(self, text: str, error: bool = True, func_name: str | None = None,
                       user: discord.User | None = None):
        name_str = ''
        if func_name:
            func_name = f' в {func_name}'
        if user:
            name_str = f' у {user.name}'
        if error:
            content = f'Произошла ошибка{func_name}{name_str}:\n```\n{text}\n```'
        else:
            content = f'Лог{func_name}{name_str}:\n```\n{text}\n```'

        log_channel_id = data.log_channel_id
        if not log_channel_id:
            print(content)
            return
        channel = self.bot.get_channel(log_channel_id)
        if channel:
            await channel.send(content)

    @app_commands.command(name='bridge_set_log_channel', description='Установить каналов логов моста.')
    @app_commands.describe(channel='Выберите канал.')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_set_log_channel(self, interaction: Interaction, channel: discord.TextChannel):
        try:
            data.log_channel_id = channel.id
            await interaction.response.send_message('Канал установлен', ephemeral=True)
        except Exception as e:
            func_name = inspect.currentframe().f_code.co_name
            print(f"Error in {func_name}: {e}")
            await self.send_log(user=interaction.user, text=e, func_name=func_name)
            await interaction.followup.send(f"Произошла ошибка:\n```\n{e}\n```", ephemeral=True)

    @app_commands.command(name='bridge_create_thread',
                          description='Создать зеркало канала в определенном telegram форуме.')
    @app_commands.describe(channel='Выберите канал.')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_create_thread(self, interaction: Interaction, channel: discord.TextChannel):
        try:
            if not self.telegram.available_forums:
                await interaction.response.send_message(
                    'В кэше моста ещё нет Telegram-форумов. Напиши любое сообщение в форум, где '
                    'есть бот, и повтори команду.',
                    ephemeral=True)
                return

            view = ViewSelectForum(cog=self, user=interaction.user, channel=channel)
            await interaction.response.send_message(
                f'Выберите форум в который будет вести канал {channel.mention}. В этом форуме автоматически создастся связанный тред.',
                view=view)
        except Exception as e:
            func_name = inspect.currentframe().f_code.co_name
            print(f"Error in {func_name}: {e}")
            await self.send_log(user=interaction.user, text=e, func_name=func_name)
            await interaction.followup.send(f"Произошла ошибка:\n```\n{e}\n```", ephemeral=True)

    @app_commands.command(name='bridge_create_strong_link',
                          description='Создать зеркало канала в определенном telegram чате.')
    @app_commands.describe(channel='Выберите канал.')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_create_strong_link(self, interaction: Interaction, channel: discord.TextChannel):
        try:
            if not self.telegram.available_groups:
                await interaction.response.send_message(
                    'В кэше моста ещё нет Telegram-групп. Напиши любое сообщение в группу, где '
                    'есть бот, и повтори команду — чат появится после события из collibri-tg.',
                    ephemeral=True)
                return

            view = ViewSelectGroup(cog=self, user=interaction.user, channel=channel)
            await interaction.response.send_message(
                f'Выберите группу в которую будет вести канал {channel.mention}. '
                f'Можно добавить несколько групп — просто вызовите команду повторно.',
                view=view)
        except Exception as e:
            func_name = inspect.currentframe().f_code.co_name
            print(f"Error in {func_name}: {e}")
            await self.send_log(user=interaction.user, text=e, func_name=func_name)
            await interaction.followup.send(f"Произошла ошибка:\n```\n{e}\n```", ephemeral=True)

    @app_commands.command(name='bridge_create_announcements_link',
                          description='Создать зеркало канала в определенном telegram канале/блоге.')
    @app_commands.describe(channel='Выберите канал.')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_create_announcements_link(self, interaction: Interaction, channel: discord.TextChannel):
        try:
            if not self.telegram.available_channels:
                await interaction.response.send_message(
                    'В кэше моста ещё нет Telegram-каналов. Напиши любое сообщение в канал, где '
                    'есть бот, и повтори команду — чат появится после события из collibri-tg.',
                    ephemeral=True)
                return

            view = ViewSelectChannel(cog=self, user=interaction.user, channel=channel)
            await interaction.response.send_message(
                f'Выберите канал/блог в который будет вести канал {channel.mention}. '
                f'Можно добавить несколько — просто вызовите команду повторно.',
                view=view)
        except Exception as e:
            func_name = inspect.currentframe().f_code.co_name
            print(f"Error in {func_name}: {e}")
            await self.send_log(user=interaction.user, text=e, func_name=func_name)
            await interaction.followup.send(f"Произошла ошибка:\n```\n{e}\n```", ephemeral=True)

    @app_commands.command(name='bridge_list_links', description='Показать все Telegram-привязки канала.')
    @app_commands.describe(channel='Discord-канал.')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_list_links(self, interaction: Interaction, channel: discord.TextChannel):
        links = self.db.get_chat_links_by_discord(channel.id)
        if not links:
            await interaction.response.send_message(
                f'К {channel.mention} не привязан ни один Telegram-чат.', ephemeral=True)
            return

        lines = [f'Привязки для {channel.mention}:']
        for link in links:
            title = '<недоступен>'
            try:
                tg = await self.telegram.get_chat(link.telegram_chat_id)
                title = tg.title or tg.username or str(link.telegram_chat_id)
            except Exception:
                pass
            topic = f', topic `{link.telegram_topic_id}`' if link.telegram_topic_id and link.telegram_topic_id > 0 else ''
            lines.append(f'- `{link.id}` → **{title}** (`{link.telegram_chat_id}`{topic})')

        await interaction.response.send_message('\n'.join(lines), ephemeral=True)

    @app_commands.command(name='bridge_remove_link', description='Удалить одну привязку из канала.')
    @app_commands.describe(link_id='ID привязки (см. /bridge_list_links).')
    @app_commands.guilds(config.GUILD_ID)
    @app_commands.default_permissions(administrator=True)
    async def bridge_remove_link(self, interaction: Interaction, link_id: int):
        link = self.db.get_chat_link(link_id, 'link_id')
        if not link:
            await interaction.response.send_message('Привязка не найдена.', ephemeral=True)
            return
        self.db.del_chat_link(link_id)
        await interaction.response.send_message(f'Привязка `{link_id}` удалена.', ephemeral=True)

    async def send_warning_about_announcements(self, message: discord.Message):
        try:
            await message.author.send(
                content=f'Чтобы сообщение отправилось через мост, необходимо использовать функцию каналов с объявлениями "Опубликовать". '
                        f'Настоятельно рекомендую не дробить сообщения на несколько, а отправлять все за один раз (или изменять существующее сообщение).'
                        f'После публикации автоматически создастся ветка.'
            )
        except Exception as e:
            print('send_warning_about_announcements error:', e)
            await self.send_log(
                text=e,
                error=True,
                func_name='send_warning_about_announcements',
                user=message.author,
            )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        try:
            if message.webhook_id:
                return

            if message.content == '!reload':
                print('Reloading...')
                await self.bot.reload_extension('modules.bridge.bridge')
                return

            links = self.db.get_chat_links_by_discord(message.channel.id)
            if not links:
                return

            # Отфильтровать недоступные Telegram-чаты
            valid_links: list[DataTypes.ChatLink] = []
            for cl in links:
                try:
                    await self.telegram.get_chat(cl.telegram_chat_id)
                    valid_links.append(cl)
                except Exception as e:
                    print("Чат не найден или неверный telegram_chat_id:", e)
                    await self.send_log(
                        text=f'Чат не найден или неверный telegram_chat_id: {e}',
                        error=True,
                        func_name='on_message',
                        user=message.author,
                    )

            if not valid_links:
                return

            ozernik = self.db.get_user_by_discord_id(message.author.id)

            if ozernik is None:
                self.db.add_user(discord_id=message.author.id)
                ozernik = self.db.get_user_by_discord_id(message.author.id)

            for link in valid_links:
                if message.author == self.bot.user:
                    print('main_bot_message')
                    await self.telegram.send_main_bot_message(link, message)
                    continue

                if not ozernik.telegram_id:
                    print('unregistered_in_telegram_user_message')
                    await self.telegram.send_repeater_message(link, message)
                    continue

                if ozernik.telegram_bot_id:
                    print('with_bot_user_message')
                    await self.on_user_with_bot_message(message, link)
                    continue

                print('user_message')
                await self.on_user_message(message, link)

        except Exception as e:
            print(f"on_message error: {e}")

    async def edit_webhook_message(
            self,
            chat_link: DataTypes.ChatLink,
            discord_message_id: int,
            text: str,
    ) -> None:
        """Правит сообщение моста в Discord через collibri-ds.

        Транспорт правит только сообщения бота (discord.py
        fetch_message + message.edit), а мост отправляет вебхуком, поэтому
        правка сообщения вебхука, скорее всего, не пройдёт — это ограничение
        транспорта, а не моста.
        """
        try:
            client = TransportBridge.get().ds
            # Сообщения моста отправлены вебхуком, поэтому правим именно его.
            await asyncio.to_thread(
                client.edit,
                chat_link.discord_channel_id,
                discord_message_id,
                text,
                webhook=True,
            )
        except Exception as e:
            print(f'edit_webhook_message error: {e}')

    async def on_message_edit(self, before: discord.Message, after: discord.Message):
        """
        Правка сообщения в Discord → правит копию в каждом Telegram-чате связки.

        Правки приходят и для вложений (embed), поэтому сверяем текст:
        если он не изменился — ничего не делаем.
        """
        try:
            if after.webhook_id:
                return

            if before.content == after.content:
                return

            links = self.db.get_message_links_by_discord(after.id)
            if not links:
                return

            text = await self.telegram.get_text(after, have_title=False)

            for link in links:
                await self.telegram.edit_telegram_message(link, text)

        except Exception as e:
            print(f'on_message_edit error: {e}')

    async def on_user_message(self, message: discord.Message, chat_link: DataTypes.ChatLink):
        """Заглушка — реализация должна быть в вашем проекте. Дефолт — репитер."""
        await self.telegram.send_repeater_message(chat_link, message)

    async def on_user_with_bot_message(self, message: discord.Message, chat_link: DataTypes.ChatLink):
        """Заглушка — реализация должна быть в вашем проекте. Дефолт — репитер."""
        await self.telegram.send_repeater_message(chat_link, message)

    async def get_avatar(self, telegram_user_id: int) -> str:
        """Аватар для вебхука: Discord-аватар связанного пользователя или запасной."""
        try:
            ozernik = self.db.get_user_by_telegram_id(telegram_user_id)
            avatar_url = None

            if getattr(ozernik, 'discord_id', None):
                user = await self.bot.fetch_user(ozernik.discord_id)
                avatar_url = user.display_avatar.url

            if not avatar_url:
                avatar_url = random_avatar(telegram_user_id)

            return avatar_url
        except Exception as e:
            print(f"get_avatar error: {e}")
            return random_avatar(telegram_user_id)

    @staticmethod
    def get_reply_ping(ds_message: discord.Message, for_telegram: bool = False) -> str:
        try:
            if for_telegram:
                # В Telegram работает HTML, `**имя**` и `<@id>` там не разметка,
                # а обычный текст (а `<@id>` ещё и ломает разбор HTML).
                return f'<b>{html.escape(ds_message.author.display_name)}</b>'

            if not ds_message.webhook_id:
                reply_ping = ds_message.author.mention
            else:
                reply_ping = f'**{ds_message.author.display_name}**'
            return reply_ping
        except Exception as e:
            print(f"get_reply_ping error: {e}")

    @staticmethod
    def remove_unnecessary_markup(text: str) -> str:
        try:
            text = text.replace('\n', ' ')
            text = text.replace('**', '')

            if text.startswith('### '):
                text = text.replace('### ', '', 1)
            elif text.startswith('## '):
                text = text.replace('## ', '', 1)
            elif text.startswith('# '):
                text = text.replace('# ', '', 1)
            elif text.startswith('-# '):
                text = text.replace('-# ', '', 1)

            text = text.replace('https://', '')
            text = text.replace('http://', '')

            return text
        except Exception as e:
            print(f"remove_unnecessary_markup error: {e}")

    async def get_reply_body(self, ds_message: discord.Message,
                             for_telegram: bool = False) -> tuple[str, str]:
        try:
            reply_text = ds_message.clean_content

            if ds_message.webhook_id:
                lines = reply_text.splitlines(keepends=True)

                if lines and lines[0].startswith('-# ┏  '):
                    reply_text = ''.join(lines[1:])

            reply_text = self.remove_unnecessary_markup(reply_text)

            if len(ds_message.author.display_name) / 2 + len(reply_text) > 30:
                reply_text = reply_text[:30] + "..."

            reply_mention = f'https://discord.com/channels/{ds_message.guild.id}/{ds_message.channel.id}/{ds_message.id}'

            if for_telegram:
                # Для Telegram — настоящая ссылка средствами HTML.
                # Голый URL в цитату не ставим: в чате он виден как текст
                # и превращается в мусор из слэшей.
                if reply_text:
                    reply_body = f'<a href="{reply_mention}">{html.escape(reply_text)}</a>'
                else:
                    reply_body = '<i>(вложение)</i>'
            elif reply_text:
                reply_body = f'[{reply_text}]({reply_mention})'
            else:
                reply_body = f'{reply_mention}'

            return reply_body, reply_mention
        except Exception as e:
            print(f"get_reply_body error: {e}")
            return '', ''

    @staticmethod
    def format_origin(message: telegram.Message, content: str, for_telegram: bool = False) -> str:
        try:
            origin = message.forward_origin

            title = 'Неизвестно'
            match origin.type:
                case "user":
                    title = origin.sender_user.full_name

                case "hidden_user":
                    title = origin.sender_user_name

                case "chat":
                    title = origin.sender_chat.title

                case "channel":
                    title = origin.chat.title

            if for_telegram:
                # `> ###`, `-#` — разметка Discord, в Telegram HTML она не работает
                # и видна как текст, поэтому для TG собираем blockquote.
                return (
                    '<blockquote>'
                    f'<i>↪ Переслано</i>\n{content}\n'
                    f'<i>{html.escape(title or "Неизвестно")}</i>'
                    '</blockquote>'
                )

            content = content.replace('\n', '\n> ### ')

            content = (
                '> -# ↪ *Переслано*\n'
                f'> ### {content}\n'
                f'> -# {title} • <t:{int(origin.date.timestamp())}:R>\n'
            )

            return content

        except Exception as e:
            print(f"get_origin error: {e}")

    @staticmethod
    def get_external_reply_sender_name(message) -> str:
        ext = message.external_reply
        if ext is None:
            return 'Неизвестный пользователь'

        origin = ext.origin

        sender_user = getattr(origin, "sender_user", None)
        if sender_user is not None:
            return sender_user.full_name

        sender_user_name = getattr(origin, "sender_user_name", None)
        if sender_user_name is not None:
            return sender_user_name

        sender_chat = getattr(origin, "sender_chat", None)
        if sender_chat is not None:
            return sender_chat.title

        origin_chat = getattr(origin, "chat", None)
        if origin_chat is not None:
            return origin_chat.title

        return 'Неизвестный пользователь'

    async def get_content(self, message: telegram.Message, chat_link: DataTypes.ChatLink,
                          for_telegram: bool = False) -> tuple[str, str]:
        try:
            if for_telegram:
                # В Telegram отправляем с parse_mode='HTML', поэтому берём HTML-версию.
                # text_markdown_v2 — это исходник MarkdownV2: в HTML-режиме он виден
                # сырым текстом (\[ \] \( \) \_ и ссылки [текст](https://...)).
                content = message.text_html or message.caption_html or ''
            else:
                content = message.text_markdown_v2 or message.caption_markdown_v2 or ''

            content = re.sub(r"@everyone", r"@evеryone", content)
            content = re.sub(r"@here", r"@hеre", content)

            reply_block = ''

            if message.forward_origin:
                content = self.format_origin(message, content, for_telegram=for_telegram)

            if message.reply_to_message is not None:
                tg_replied_message = message.reply_to_message
                if tg_replied_message.forum_topic_created is None:

                    replied_message_link = self.db.get_message_link(
                        message_id=tg_replied_message.message_id,
                        mess_type="telegram",
                        chat_link_id=chat_link.id,
                    )

                    if replied_message_link:
                        channel = self.bot.get_channel(chat_link.discord_channel_id)
                        ds_replied_message: discord.Message = await channel.fetch_message(
                            replied_message_link.discord_message_id)

                        reply_ping = self.get_reply_ping(ds_replied_message, for_telegram=for_telegram)
                        reply_body, _ = await self.get_reply_body(ds_replied_message, for_telegram=for_telegram)

                        if for_telegram:
                            reply_block = f'<i>┏  {reply_ping}╺╸{reply_body}</i>\n'
                        else:
                            reply_block = f'-# ┏  {reply_ping}╺╸**{reply_body}**\n'
                    else:
                        reply_block = f'-# ┏  **{message.reply_to_message.from_user.full_name}**╺╸**Неизвестное сообщение**\n'

            if message.external_reply is not None:
                external_reply = message.external_reply

                external_message_id = getattr(external_reply, "message_id", None)
                external_chat = getattr(external_reply, "chat", None)

                if external_message_id is not None and external_chat is not None:
                    discord_message_link = self.db.deep_get_discord_message_link(external_message_id,
                                                                                 external_chat.id)

                    if discord_message_link:
                        channel = self.bot.get_channel(discord_message_link.chat_link.discord_channel_id)
                        ds_replied_message: discord.Message = await channel.fetch_message(
                            discord_message_link.discord_message_id)

                        reply_ping = self.get_reply_ping(ds_replied_message)
                        reply_body, reply_mention = await self.get_reply_body(ds_replied_message)
                        reply_block = f'-# ┏  {reply_ping}╺╸**{reply_mention}**\n'
                    else:
                        text = getattr(message.quote, 'text', None)
                        if text is not None:
                            text = text.replace('\n', '\n> ')
                        reply_block = f'-# ┏  **{self.get_external_reply_sender_name(message)}**╺╸**{external_chat.title}**\n> {text}\n'

            return content, reply_block
        except Exception as e:
            print(f"get_content error: {e}")

    async def get_username(self, telegram_user: telegram.User) -> str:
        try:
            username = telegram_user.username

            ozernik = self.db.get_user_by_telegram_id(telegram_user.id)

            if getattr(ozernik, 'discord_id', None):
                user = await self.bot.fetch_user(ozernik.discord_id)
                username = user.display_name

            return username
        except Exception as e:
            print(f"get_username error: {e}")

    async def send_webhook_message(
            self,
            chat_link: DataTypes.ChatLink,
            tg_messages: list[telegram.Message],
            files: list,
            delete_files: bool = True,
    ) -> discord.Message | None:
        """Отправляет сообщение из Telegram в Discord через вебхук collibri-ds."""
        try:
            if not tg_messages:
                print("Список tg_messages пустой")
                return None

            tg_message = tg_messages[0]
            content, reply_block = await self.get_content(tg_message, chat_link)
            username = await self.get_username(tg_message.from_user) if tg_message.from_user else 'unknown'
            avatar_url = await self.get_avatar(tg_message.from_user.id) if tg_message.from_user else random_avatar(
                0)

            existing_files = [file for file in files if os.path.exists(file)]

            # ВАЖНО: транспорт создаёт/ищет вебхук сам (DISCORD_WEBHOOK_NAME),
            # Озерник больше не управляет вебхуками Discord.
            result = await asyncio.to_thread(
                TransportBridge.get().ds.send_webhook,
                chat_link.discord_channel_id,
                reply_block + content,
                username=username,
                avatar_url=avatar_url,
                files=existing_files or None,
            )
            message = SimpleNamespace(id=result.get("message_id"))
            ozernik = self.db.get_user_by_telegram_id(tg_message.from_user.id) if tg_message.from_user else None

            self.db.add_message_link(
                user_id=getattr(ozernik, 'id', None),
                link_chat_id=chat_link.id,
                discord_message_id=message.id,
                telegram_message_id=tg_message.id,
                text=content,
                repeater_id=tg_message.from_user.id if tg_message.from_user else None
            )

            if delete_files:
                for file in existing_files:
                    with suppress(FileNotFoundError):
                        os.remove(file)

            return message

        except Exception as e:
            print(f"send_webhook_message error: {e}")
            return None


class SentTgMessage:
    """Результат отправки через collibri-tg в форме, которую ждёт мост."""

    def __init__(self, message_id, text=None):
        self.message_id = message_id
        self.id = message_id
        self.text = text
        self.caption = None


def _reply_kwargs(reply_parameters) -> dict:
    """reply_to + quote + quote_entities для вызовов collibri-tg."""
    if reply_parameters is None:
        return {}
    if isinstance(reply_parameters, dict):
        message_id = reply_parameters.get("message_id")
        quote = reply_parameters.get("quote")
        quote_entities = reply_parameters.get("quote_entities")
    else:
        message_id = getattr(reply_parameters, "message_id", None)
        quote = getattr(reply_parameters, "quote", None)
        quote_entities = getattr(reply_parameters, "quote_entities", None)

    kwargs = {"reply_to": message_id}
    # Транспорт кладёт quote в reply_parameters только при наличии reply_to.
    if message_id is not None:
        if quote:
            kwargs["quote"] = quote
        if quote_entities:
            kwargs["quote_entities"] = _entities_to_dicts(quote_entities)
    return kwargs


def _entities_to_dicts(entities) -> list[dict]:
    """PTB-сущности Telegram → JSON-словари для транспорта."""
    result = []
    for entity in entities or []:
        data = entity.to_dict() if hasattr(entity, "to_dict") else dict(entity)
        data = dict(data)
        if "type" in data and not isinstance(data["type"], str):
            data["type"] = getattr(data["type"], "value", str(data["type"]))
        result.append(data)
    return result


class TelegramSender:
    """Асинхронная обёртка над collibri-tg в форме, которую ждал старый мост."""

    username = "бот"

    def __init__(self, name: str = "main"):
        self.name = name

    @property
    def id(self):
        # id своего бота нужен для записи repeater_id в таблицу связок.
        return TransportBridge.get().bot_ids.get(self.name, 0)

    def _client(self):
        return TransportBridge.get().tg

    async def send_message(self, chat_id, text, *, message_thread_id=None,
                           parse_mode="HTML", disable_web_page_preview=True,
                           reply_parameters=None, **kwargs):
        reply = _reply_kwargs(reply_parameters)
        try:
            result = await asyncio.to_thread(
                self._client().send,
                chat_id,
                text or "",
                sender=self.name,
                thread_id=message_thread_id,
                parse_mode=parse_mode,
                disable_preview=disable_web_page_preview,
                **reply,
            )
        except TransportError as e:
            # Транспорт может не знать бота repeater_1/repeater_2 (в панели
            # заведён только main) — не теряем сообщение, шлём главным.
            if self.name == "main" or "неизвестный бот" not in str(e).lower():
                raise
            print(f'[bridge] {self.name} нет в collibri-tg: {e}; шлю через main')
            result = await asyncio.to_thread(
                self._client().send,
                chat_id,
                text or "",
                sender="main",
                thread_id=message_thread_id,
                parse_mode=parse_mode,
                disable_preview=disable_web_page_preview,
                **reply,
            )
        return SentTgMessage(result.get("message_id"), text)

    def send_media_sync(self, chat_id, file_path, *, kind="document", caption=None,
                        message_thread_id=None, reply_parameters=None):
        reply = _reply_kwargs(reply_parameters)
        try:
            return self._client().send_media(
                chat_id,
                file_path,
                kind=kind,
                caption=caption,
                sender=self.name,
                thread_id=message_thread_id,
                **reply,
            )
        except TransportError as e:
            # Транспорт может не знать бота repeater_1/repeater_2 (в панели
            # заведён только main) — не теряем сообщение, шлём главным.
            if self.name != "main" and ("неизвестный бот" in str(e).lower()):
                print(f'[bridge] {self.name} нет в collibri-tg: {e}; шлю через main')
                return self._client().send_media(
                    chat_id,
                    file_path,
                    kind=kind,
                    caption=caption,
                    sender="main",
                    thread_id=message_thread_id,
                    **reply,
                )
            raise

    def send_media_group_sync(self, chat_id, items, *, message_thread_id=None,
                              reply_parameters=None):
        reply = _reply_kwargs(reply_parameters)
        try:
            result = self._client().send_media_group(
                chat_id,
                items,
                sender=self.name,
                thread_id=message_thread_id,
                **reply,
            )
        except TransportError as e:
            if self.name != "main" and ("неизвестный бот" in str(e).lower()):
                print(f'[bridge] {self.name} нет в collibri-tg: {e}; шлю через main')
                result = self._client().send_media_group(
                    chat_id,
                    items,
                    sender="main",
                    thread_id=message_thread_id,
                    **reply,
                )
            else:
                raise
        return result.get("message_ids") or []

    async def get_chat(self, chat_id):
        # Совместимость со старым кодом: отправитель — главный бот.
        data = await asyncio.to_thread(self._client().get_chat, int(chat_id))
        return SimpleNamespace(
            id=data.get("id", chat_id),
            title=data.get("title"),
            username=data.get("username"),
            type=data.get("type"),
            is_forum=bool(data.get("is_forum")),
            linked_chat_id=data.get("linked_chat_id"),
        )


class Telegram:
    def __init__(self, cog: Bridge):
        self.cog = cog

        self.sender = TelegramSender("main")

        self.available_groups: set = set()
        self.available_forums: set = set()
        self.available_channels: set = set()

        self.chats: set = set()

        # Кэш известных чатов (id -> снимок). Telegram отдаёт каждый апдейт только
        # одному поллеру, поэтому после рестарта/деплоя списки чатов оказывались
        # пустыми, и привязку нельзя было создать, пока в группе снова не напишут
        # сообщение. Теперь список восстанавливается с диска.
        self._chats_cache: dict[int, dict] = {}
        self._load_chats_cache()

        self.chat_locks = defaultdict(asyncio.Lock)

        self.attachments_index = 0

        self._repeaters_memory: dict[tuple[int, int], dict[str, int]] = {}

        self.entities = {}

        # Имена пользователей Telegram из входящих апдейтов: транспорт не
        # отдаёт getChatMember, а username нужен для ссылок в Discord → TG.
        self._usernames: dict[int, str] = {}

        self.albums = defaultdict(list)
        self.album_tasks = {}

        # id ботов, через которых шлёт транспорт (main + ретрансляторы):
        # по ним отсекаем собственные сообщения, иначе мост зациклится.
        self._own_bot_ids: set[int] = set()

        self._poll_task = None
        self._stopped = False
        self._cursor: int | None = None
        self._cursor_saved_at = 0.0

    async def get_chat(self, chat_id: int):
        """Информация о чате через collibri-tg (атрибуты, как у telegram.Chat)."""
        data = await asyncio.to_thread(
            TransportBridge.get().tg.get_chat, int(chat_id)
        )
        return SimpleNamespace(
            id=data.get("id", chat_id),
            title=data.get("title"),
            username=data.get("username"),
            type=data.get("type"),
            is_forum=bool(data.get("is_forum")),
            linked_chat_id=data.get("linked_chat_id"),
        )

    def get_repeater(self, chat_link: DataTypes.ChatLink, user_id: int) -> tuple[TelegramSender, bool]:
        chat_ids = (chat_link.telegram_chat_id, chat_link.telegram_topic_id)
        replace = False

        if chat_ids not in self._repeaters_memory:
            self._repeaters_memory[chat_ids] = {
                'index': 1,
                'user_id': user_id,
            }
            replace = True

        elif self._repeaters_memory[chat_ids]['user_id'] != user_id:
            self._repeaters_memory[chat_ids]['index'] += 1
            self._repeaters_memory[chat_ids]['user_id'] = user_id
            replace = True

        # Транспорт сам знает ботов; имена ретрансляторов — repeater_1 / repeater_2.
        if self._repeaters_memory[chat_ids]['index'] % 2 == 0:
            return TelegramSender("repeater_1"), replace
        else:
            return TelegramSender("repeater_2"), replace

    async def edit_telegram_message(self, message_link: DataTypes.MessageLink, text: str) -> None:
        """Правит текст (или подпись) сообщения в Telegram через collibri-tg."""
        chat_link = message_link.chat_link
        client = TransportBridge.get().tg

        sender = 'main'
        if message_link.repeater_id:
            for name, bot_id in TransportBridge.get().bot_ids.items():
                if bot_id == message_link.repeater_id:
                    sender = name
                    break

        try:
            await asyncio.to_thread(
                client.edit,
                chat_link.telegram_chat_id,
                message_link.telegram_message_id,
                text=text,
                sender=sender,
            )
            self.cog.db.set_message_text(message_link.id, text)
        except Exception as e:
            if 'not modified' in str(e).lower():
                return
            print(f'edit_telegram_message (текст) не удалось: {e}')
            await self._edit_telegram_caption(message_link, text, sender)

    async def _edit_telegram_caption(self, message_link: DataTypes.MessageLink, text: str, sender: str = 'main') -> None:
        """Подпись медиа правится отдельным полем caption."""
        try:
            await asyncio.to_thread(
                TransportBridge.get().tg.edit,
                message_link.chat_link.telegram_chat_id,
                message_link.telegram_message_id,
                caption=text,
                sender=sender,
            )
            self.cog.db.set_message_text(message_link.id, text)
        except Exception as e:
            print(f'edit_telegram_message (подпись) не удалось: {e}')

    async def create_forum_topic(self, chat_id: int, name: str, sender: str = 'main') -> int | None:
        """Создаёт тему форума в Telegram и возвращает message_thread_id."""
        result = await asyncio.to_thread(
            TransportBridge.get().tg.forum_topic, int(chat_id), name, sender=sender
        )
        return (result or {}).get("message_thread_id")

    def get_sender_bot(self, chat_link: DataTypes.ChatLink, user_id: int) -> TelegramSender:
        """Кем отправлять сообщение в чат: ретранслятором, если он есть в транспорте."""
        try:
            bot, _ = self.get_repeater(chat_link, user_id)
            return bot
        except Exception as e:
            print(f'get_sender_bot error: {e}')
            return self.sender

    # ---------- кэш известных telegram-чатов ----------

    def _chat_to_cache(self, chat: telegram.Chat) -> dict:
        return {
            'id': chat.id,
            'type': chat.type,
            'title': chat.title,
            'username': getattr(chat, 'username', None),
            'is_forum': bool(getattr(chat, 'is_forum', False)),
        }

    def _chat_from_cache(self, item: dict) -> telegram.Chat | None:
        if not item.get('id') or not item.get('type'):
            return None

        try:
            return telegram.Chat(
                id=item['id'],
                type=item['type'],
                title=item.get('title') or None,
                is_forum=bool(item.get('is_forum', False)),
            )
        except TypeError:
            # В части версий PTB is_forum не принимается конструктором.
            try:
                return telegram.Chat(
                    id=item['id'],
                    type=item['type'],
                    title=item.get('title') or None,
                )
            except Exception as e:
                print(f'[bridge] кэш чатов: не удалось восстановить {item!r}: {e}')
                return None
        except Exception as e:
            print(f'[bridge] кэш чатов: не удалось восстановить {item!r}: {e}')
            return None

    def _remember_chat(self, chat: telegram.Chat) -> bool:
        """Кладёт чат в списки. Возвращает True, если данные чата изменились."""
        self.chats.add(chat)

        if chat.is_forum:
            self.available_forums.add(chat)

        elif chat.type == 'group' or chat.type == 'supergroup':
            self.available_groups.add(chat)

        elif chat.type == 'channel':
            self.available_channels.add(chat)

        snapshot = self._chat_to_cache(chat)
        if self._chats_cache.get(chat.id) == snapshot:
            return False

        self._chats_cache[chat.id] = snapshot
        return True

    def _save_chats_cache(self) -> None:
        try:
            data.known_chats = list(self._chats_cache.values())
        except Exception as e:
            print(f'[bridge] не удалось сохранить кэш чатов: {e}')

    def _load_chats_cache(self) -> None:
        cached = data.known_chats or []
        restored = 0

        for item in cached:
            try:
                chat = self._chat_from_cache(item)
            except Exception as e:
                print(f'[bridge] кэш чатов: пропущена запись {item!r}: {e}')
                continue

            if chat is not None:
                self._remember_chat(chat)
                restored += 1

        if restored:
            print(
                f'[bridge] из кэша восстановлено telegram-чатов: {restored} '
                f'(групп: {len(self.available_groups)}, '
                f'форумов: {len(self.available_forums)}, '
                f'каналов: {len(self.available_channels)})'
            )

    def add_chat(self, chat: telegram.Chat):  # noqa
        if self._remember_chat(chat):
            self._save_chats_cache()

    def add_entities(self, message):
        # SentTgMessage (результат транспорта) не несёт entities/чата:
        # в этом случае запоминать нечего.
        chat = getattr(message, "chat", None)
        if chat is None:
            return
        self.entities[
            (message.id, chat.id, message.message_thread_id)
        ] = message.entities or message.caption_entities

    async def save_discord_attachments(self, message: discord.Message) -> list[str]:
        files = []
        base_dir = os.path.dirname(os.path.abspath(__file__))
        temp_dir = os.path.join(base_dir, "temp")
        os.makedirs(temp_dir, exist_ok=True)

        if message.attachments:
            for attachment in message.attachments:
                name, ext = os.path.splitext(attachment.filename)
                unique_name = f"{name}_{self.attachments_index}{ext}"
                file_path = os.path.join(temp_dir, unique_name)

                await attachment.save(file_path)  # noqa
                files.append(file_path)
                self.attachments_index += 1

        if message.stickers:
            sticker = message.stickers[0]
            file_path = os.path.join(temp_dir, f"{sticker.name}{sticker.format}")
            await sticker.save(file_path)
            files.append(file_path)

        return files

    async def get_username(self, user_id: int) -> str:
        # Сначала кэш из входящих событий (handle_update), затем best-effort
        # через getChatMember транспорта.
        if self._usernames.get(user_id):
            return self._usernames[user_id]

        client = TransportBridge.get().tg
        for chat in list(self.chats):
            try:
                member = await asyncio.to_thread(client.chat_member, chat.id, user_id)
            except Exception:
                continue
            user = (member or {}).get("user") or {}
            username = user.get("username")
            if username:
                self._usernames[user_id] = username
                return username
        return 'username'

    async def get_hat(self, author: discord.User) -> str:
        ozernik = self.cog.db.get_user_by_discord_id(author.id)
        if ozernik is None:
            return f'<b><a>{author.display_name}</a></b>:\n'

        if ozernik.telegram_id:
            username = await self.get_username(ozernik.telegram_id)
            return f'<b><a href="https://t.me/{username}">@{author.display_name}</a></b>:\n'

        return f'<b><a href="https://t.me/addlist/hFRN5LR90SliN2Iy">{author.display_name}</a></b>:\n'

    async def _check_bot_member(self, chat_id: int, name: str) -> tuple[bool, str]:
        """Проверяет, что бот name есть в чате и (для main) админ/создатель."""
        bot_id = TransportBridge.get().bot_ids.get(name)
        if not bot_id:
            return True, ''

        try:
            member = await asyncio.to_thread(
                TransportBridge.get().tg.chat_member, chat_id, bot_id
            )
        except Exception as e:
            return False, f"Бот {name} не найден в чате: {e}"

        if name == 'main':
            status = (member or {}).get('status')
            if status not in ('administrator', 'creator'):
                return False, "Главный бот должен быть администратором."

        return True, ''

    async def check_bots_exist(self, chat_id: int, check_can_manage_topics: bool = True) -> tuple[bool, str]:
        try:
            await self.get_chat(chat_id)
        except Exception as e:
            return False, f"Чат недоступен: {e}"

        try:
            main_id = TransportBridge.get().bot_ids.get('main')
            if main_id:
                member = await asyncio.to_thread(
                    TransportBridge.get().tg.chat_member, chat_id, main_id
                )
                status = (member or {}).get('status')
                if status not in ('administrator', 'creator'):
                    return False, "Главный бот должен быть администратором."
                if check_can_manage_topics and not (member or {}).get('can_manage_topics'):
                    return False, "У главного бота нет прав на управление темами (форумом)."
        except Exception as e:
            return False, f"Ошибка Telegram API: {e}"

        for name in ('repeater_1', 'repeater_2'):
            ok, mess = await self._check_bot_member(chat_id, name)
            if not ok:
                return False, mess

        return True, "Все проверки пройдены успешно!"

    async def check_announce_linked_chat_bots_exist(self, announce_chat_id: int) -> tuple[bool, str]:
        try:
            channel = await self.get_chat(announce_chat_id)

            if not channel.linked_chat_id:
                return False, f"Чат обсуждения отсутствует. Включите комментарии."

            linked_id = channel.linked_chat_id
            main_id = TransportBridge.get().bot_ids.get('main')
            if main_id:
                member = await asyncio.to_thread(
                    TransportBridge.get().tg.chat_member, linked_id, main_id
                )
                status = (member or {}).get('status')
                if status not in ('administrator', 'creator'):
                    return False, "Главный бот должен быть администратором в связанном чате обсуждений."

            for name in ('repeater_1', 'repeater_2'):
                ok, mess = await self._check_bot_member(linked_id, name)
                if not ok:
                    return False, mess

            return True, "Все проверки пройдены успешно!"
        except Exception as e:
            return False, f"Ошибка Telegram API: {e}"

    async def get_formatted_content(self, message: discord.Message) -> str:
        content = markdown_to_html_custom(message.clean_content)
        for user in message.mentions:
            ozernik = self.cog.db.get_user_by_discord_id(user.id)
            if getattr(ozernik, 'telegram_id', None):
                content = content.replace(
                    f"@{user.display_name}",
                    f'<a href="tg://user?id={ozernik.telegram_id}">@{user.display_name}</a>'
                )
                continue
            else:
                content = content.replace(
                    f"@{user.display_name}",
                    f"@{user.name}"
                )
                continue

        for channel in message.channel_mentions:
            chat_link = self.cog.db.get_chat_link(channel.id, 'discord')
            if chat_link:
                chat_id = str(chat_link.telegram_chat_id).replace('-100', '')
                topic_id = f'/{chat_link.telegram_topic_id}' if chat_link.telegram_topic_id else ''
                content = content.replace(
                    f"#{channel.name}",
                    f'<a href="https://t.me/c/{chat_id}{topic_id}">#{channel.name}</a>'
                )

        for role in message.role_mentions:
            content = content.replace(f"&lt;@&amp;{role.id}&gt;", f"@{role.name}")

        pattern = re.compile(
            r"https://discord\.com/channels/(\d+)/(\d+)/(\d+)"
        )
        for match in pattern.finditer(content):
            full_link = match.group(0)

            guild_id, channel_id, discord_message_id = match.groups()

            channel_id_int = int(channel_id)
            discord_message_id_int = int(discord_message_id)

            chat_link = self.cog.db.get_chat_link(channel_id_int, 'discord')
            message_link = self.cog.db.get_message_link(discord_message_id_int, 'discord')

            channel = self.cog.bot.get_channel(channel_id_int)
            channel_name = getattr(channel, 'name', None) if channel else "неизвестный-канал"
            channel_name = html.escape(channel_name)

            if chat_link and message_link:
                chat_id = str(chat_link.telegram_chat_id).removeprefix("-100")
                telegram_message_id = message_link.telegram_message_id

                if chat_link.telegram_topic_id:
                    tg_link = (
                        f"https://t.me/c/{chat_id}/"
                        f"{chat_link.telegram_topic_id}/"
                        f"{telegram_message_id}"
                    )
                else:
                    tg_link = f"https://t.me/c/{chat_id}/{telegram_message_id}"

                replacement = f'<u><a href="{tg_link}">#{channel_name}▸</a></u>'
            else:
                replacement = f'<u><a href="{full_link}">#{channel_name}▸</a></u>'

            content = content.replace(full_link, replacement)

        return content

    async def get_text(self, message: discord.Message, have_title: bool = False):
        try:
            title, body = str(), str()

            if have_title:
                title = await self.get_hat(message.author)

            if message.content:
                body = await self.get_formatted_content(message)

            text = title + body
            return text
        except Exception as e:
            print('get_text error: ', e)

    def is_repeater(self, user_id: int) -> bool:
        # id ботов забираем из collibri-tg (/stats); без них отличить свои
        # сообщения от чужих нельзя и мост зациклится.
        return user_id in self._own_bot_ids

    @staticmethod
    def get_media_kind(file_path: str) -> str:
        ext = Path(file_path).suffix.lower()

        if ext in {".jpg", ".jpeg", ".png"}:
            return "photo"
        if ext in {".mp4", ".mov", ".m4v"}:
            return "video"
        if ext in {".gif", ".webp", ".webp2"}:
            return "animation"
        if ext in {".mp3", ".wav", ".m4a", ".flac", ".ogg"}:
            return "audio"

        return "document"

    @staticmethod
    def get_album_group(kind: str) -> str | None:
        if kind in ("photo", "video"):
            return "visual"
        if kind == "audio":
            return "audio"
        if kind == "document":
            return "document"

        return None

    @staticmethod
    def chunks(items: list, size: int) -> Iterable[list]:
        for i in range(0, len(items), size):
            yield items[i:i + size]

    async def send_media_files(
            self,
            bot: TelegramSender,
            chat_id: int,
            files_path: list[str],
            *,
            message_thread_id: int | None = None,
            text: str | None = None,
            parse_mode: str | None = "HTML",
            reply_parameters=None,
            delete_after: bool = True,
            caption_once: bool = True,
            reply_once: bool = True,
    ) -> list[Message]:
        sent_messages: list[Message] = []

        caption_used = False
        reply_used = False

        def take_caption() -> str | None:
            nonlocal caption_used

            if not text:
                return None

            if caption_once:
                if caption_used:
                    return None
                caption_used = True

            return text

        def take_reply_parameters():
            nonlocal reply_used

            if reply_parameters is None:
                return None

            if reply_once:
                if reply_used:
                    return None
                reply_used = True

            return reply_parameters

        async def send_one(file_path: str):
            kind = self.get_media_kind(file_path)
            caption = take_caption()
            current_reply_parameters = take_reply_parameters()

            result = await asyncio.to_thread(
                bot.send_media_sync,
                chat_id,
                file_path,
                kind=kind,
                caption=caption,
                message_thread_id=message_thread_id,
                reply_parameters=current_reply_parameters,
            )
            return SentTgMessage(result.get("message_id"), caption)

        async def send_album(batch: list[str]):
            # Транспорт умеет sendMediaGroup: шлём альбом одним сообщением.
            caption = take_caption()
            current_reply_parameters = take_reply_parameters()
            items = [
                {
                    "media": file_path,
                    "kind": self.get_media_kind(file_path),
                    "caption": caption if i == 0 else None,
                    "parse_mode": parse_mode,
                }
                for i, file_path in enumerate(batch)
            ]
            message_ids = await asyncio.to_thread(
                bot.send_media_group_sync,
                chat_id,
                items,
                message_thread_id=message_thread_id,
                reply_parameters=current_reply_parameters,
            )
            return [
                SentTgMessage(message_id, caption if i == 0 else None)
                for i, message_id in enumerate(message_ids)
            ]

        try:
            current_batch: list[str] = []
            current_group: str | None = None

            async def flush_batch():
                nonlocal current_batch, current_group

                if not current_batch:
                    return

                if len(current_batch) == 1:
                    sent_messages.append(await send_one(current_batch[0]))
                else:
                    for batch_chunk in self.chunks(current_batch, 10):
                        if len(batch_chunk) == 1:
                            sent_messages.append(await send_one(batch_chunk[0]))
                        else:
                            messages = await send_album(batch_chunk)
                            sent_messages.extend(messages)

                current_batch = []
                current_group = None

            for file_path in files_path:
                kind = self.get_media_kind(file_path)
                album_group = self.get_album_group(kind)

                if album_group is None:
                    await flush_batch()
                    sent_messages.append(await send_one(file_path))
                    continue

                if current_group is None:
                    current_group = album_group
                    current_batch.append(file_path)
                    continue

                if current_group == album_group:
                    current_batch.append(file_path)
                else:
                    await flush_batch()
                    current_group = album_group
                    current_batch.append(file_path)

            await flush_batch()

            return sent_messages

        finally:
            if delete_after:
                for file_path in files_path:
                    with suppress(FileNotFoundError):
                        os.remove(file_path)

    @staticmethod
    async def _get_file(message: telegram.Message, bot=None):
        """Скачивает медиа сообщения Telegram через collibri-tg.

        bot оставлен в сигнатуре для совместимости вызовов: скачивание теперь
        идёт через транспорт, а не через PTB-бота.
        """
        try:
            file_path = None

            if message.photo:
                photo = message.photo[-2]
                file_path = await download_telegram_file(photo.file_id, format_='jpg')

            elif message.video:
                file_path = await download_telegram_file(message.video.file_id, format_='mp4')

            elif message.voice:
                file_path = await download_telegram_file(message.voice.file_id, format_='ogg')

            elif message.sticker:
                format_ = "tgs" if message.sticker.is_animated else "webp"
                file_path = await download_telegram_file(message.sticker.file_id, format_=format_)

            elif message.document:
                file_path = await download_telegram_file(
                    message.document.file_id,
                    format_=message.document.file_name,
                )

            elif message.video_note:
                file_path = await download_telegram_file(message.video_note.file_id, format_='mp4')

            elif message.animation:
                format_ = os.path.splitext(message.animation.file_name or "")[1].lstrip(".") or "mp4"
                file_path = await download_telegram_file(message.animation.file_id, format_=format_)

            return file_path
        except Exception as e:
            print('get_file error: ', e)

    def get_tg_reply_parameters(
            self,
            message: telegram.Message,
            source_link: DataTypes.ChatLink,
            target_link: DataTypes.ChatLink,
    ) -> SimpleNamespace | None:
        """
        Ищет в целевом TG-чате копию сообщения, на которое ответили в исходном чате.

        Строка (source_link, reply_id) даёт общий discord_message_id, а по нему в
        target_link находится копия — на неё и оформляется настоящий ответ.
        Если копия не найдена (сообщение писали до запуска моста), возвращается None
        и остаётся прежняя текстовая цитата.
        """
        replied = message.reply_to_message

        if replied is None or replied.forum_topic_created is not None:
            return None

        source_row = self.cog.db.get_message_link(
            message_id=replied.message_id,
            mess_type='telegram',
            chat_link_id=source_link.id,
        )

        if source_row is None:
            print(
                f'[bridge] reply: нет записи о сообщении {replied.message_id} '
                f'в чате {source_link.telegram_chat_id} — ответ уйдёт цитатой.'
            )
            return None

        if not source_row.discord_message_id:
            print(
                f'[bridge] reply: у сообщения {replied.message_id} пустой '
                f'discord_message_id — сопоставить копию нельзя.'
            )
            return None

        target_message_id = self.cog.db.get_peer_telegram_message_id(
            link_chat_id=target_link.id,
            discord_message_id=source_row.discord_message_id,
        )

        if target_message_id is None:
            print(
                f'[bridge] reply: в чате {target_link.telegram_chat_id} нет копии '
                f'сообщения (discord_message_id={source_row.discord_message_id}) — '
                f'ответ уйдёт цитатой.'
            )
            return None

        return SimpleNamespace(
            message_id=target_message_id,
            allow_sending_without_reply=True,
            quote=replied.text or replied.caption,
            quote_entities=self.entities.get(
                (replied.message_id, replied.chat.id, replied.message_thread_id)
            ) or replied.entities or replied.caption_entities,
        )

    async def send_telegram_to_telegram(
            self,
            source_link: DataTypes.ChatLink,
            target_link: DataTypes.ChatLink,
            tg_messages: list[telegram.Message],
            files_path: list[str],
            dc_message_id: int | None = None,
    ) -> None:
        """Пересылает сообщение из одного Telegram-чата в другой внутри одной связки."""
        if not tg_messages:
            return

        tg_message = tg_messages[0]
        sender = tg_message.from_user

        # Пишем через ретрансляторов, как и в направлении Discord → TG:
        # иначе в peer-чате все сообщения идут только от главного бота.
        bot = self.get_sender_bot(target_link, sender.id if sender is not None else 0)

        content, reply_block = await self.cog.get_content(tg_message, source_link, for_telegram=True)

        # Настоящий ответ на копию сообщения в целевом чате. Если копия не найдена —
        # остаётся текстовая цитата, и тогда её не дублируем.
        reply_parameters = self.get_tg_reply_parameters(tg_message, source_link, target_link)

        text = content if reply_parameters else reply_block + content

        if sender is not None:
            display_name = sender.full_name
            ozernik = self.cog.db.get_user_by_telegram_id(sender.id)
            if ozernik and getattr(ozernik, 'discord_id', None):
                try:
                    ds = await self.cog.bot.fetch_user(ozernik.discord_id)
                    display_name = ds.display_name
                except Exception:
                    pass

            source_title = (
                    getattr(tg_message.sender_chat, 'title', None)
                    or getattr(tg_message.chat, 'title', None)
                    or 'TG'
            )
            text = (
                    f'<b>↪ {html.escape(display_name)} (<i>{html.escape(source_title)}</i>):</b>\n'
                    + text
            )
        else:
            source_title = getattr(tg_message.chat, 'title', None) or 'TG'
            text = f'<b>↪ <i>{html.escape(source_title)}</i>:</b>\n' + text

        message_thread_id = (
            target_link.telegram_topic_id
            if target_link.telegram_topic_id and target_link.telegram_topic_id > 0
            else None
        )

        if files_path:
            sent = await self.send_media_files(
                bot=bot,
                chat_id=target_link.telegram_chat_id,
                message_thread_id=message_thread_id,
                files_path=files_path,
                text=text,
                parse_mode='HTML',
                delete_after=True,
                reply_parameters=reply_parameters,
            )
        else:
            msg = await bot.send_message(
                chat_id=target_link.telegram_chat_id,
                message_thread_id=message_thread_id,
                text=text,
                parse_mode='HTML',
                disable_web_page_preview=True,
                reply_parameters=reply_parameters,
            )
            sent = [msg]

        for sm in sent:
            ozernik = self.cog.db.get_user_by_telegram_id(sender.id) if sender else None
            self.cog.db.add_message_link(
                user_id=getattr(ozernik, 'id', None),
                link_chat_id=target_link.id,
                discord_message_id=dc_message_id or 0,
                telegram_message_id=sm.message_id,
                text=sm.text or sm.caption,
                repeater_id=bot.id,
            )

    async def process_message(self, message: telegram.Message, source_link: DataTypes.ChatLink):
        self.get_repeater(source_link, 0)

        if not message.media_group_id:
            # 1) в Discord
            files_dc = []
            f = await self._get_file(message=message)
            if f:
                files_dc.append(f)

            dc_msg = await self.cog.send_webhook_message(
                source_link, [message], files_dc, delete_files=True
            )
            dc_msg_id = dc_msg.id if dc_msg else None

            # 2) во все остальные TG-чаты этой связки
            for peer in self.cog.db.get_linked_telegram_peers(source_link):
                files_tg = []
                f = await self._get_file(message=message)
                if f:
                    files_tg.append(f)
                try:
                    await self.send_telegram_to_telegram(
                        source_link, peer, [message], files_tg, dc_msg_id
                    )
                except Exception as e:
                    print(f'send_telegram_to_telegram error (peer={peer.id}): {e}')
        else:
            group_id = message.media_group_id
            self.albums[group_id].append(message)
            if group_id not in self.album_tasks:
                self.album_tasks[group_id] = asyncio.create_task(self.process_album(source_link, group_id))

    async def handle_update(self, payload: dict) -> None:
        """Обрабатывает событие telegram.update из шины Collibri."""
        try:
            # Telegram отдаёт одно и то же сообщение каждому боту в чате,
            # а collibri-tg публикует события по каждому. Берём только главного
            # бота: ретрансляторы нужны лишь для отправки, иначе каждое
            # сообщение перешлётся столько раз, сколько ботов сидит в чате.
            if payload.get("bot") != "main":
                return

            kind = payload.get("kind")
            raw = payload.get("raw")

            if not raw:
                return

            message = Message.de_json(raw, None)

            if message is None:
                return

            chat = message.chat
            if chat is None:
                return

            self.add_chat(chat)
            self.add_entities(message)

            sender = message.from_user
            if sender is not None and getattr(sender, "username", None):
                self._usernames[sender.id] = sender.username

            # Своих ботов не пересылаем — иначе мост зациклится. Если id ботов
            # из collibri-tg не удалось получить, фильтруем всех ботов: лучше
            # не переслать чужого бота, чем поймать цикл на собственных.
            if sender is not None:
                if sender.id in self._own_bot_ids:
                    return
                if sender.is_bot and not self._own_bot_ids:
                    return

            thread_id = -1
            if message.message_thread_id and chat is not None and chat.is_forum:
                thread_id = message.message_thread_id

            if kind in ("message", "channel_post"):
                source_link = self.cog.db.get_chat_link(
                    chat_id=chat.id,
                    chat_type='telegram',
                    thread_id=thread_id,
                )

                if not source_link:
                    return

                asyncio.create_task(self.process_message(message, source_link))

            elif kind in ("edited_message", "edited_channel_post"):
                source_link = self.cog.db.get_chat_link(
                    chat_id=chat.id,
                    chat_type='telegram',
                    thread_id=thread_id,
                )

                if not source_link:
                    return

                message_link = self.cog.db.get_message_link(
                    message_id=message.message_id,
                    mess_type='telegram',
                    chat_link_id=source_link.id,
                )

                if message_link is None:
                    return

                asyncio.create_task(self.process_edited_message(message, source_link, message_link))

        except Exception as e:
            print(f'handle_update error: {e}')

    async def upd_on_message(self, update: Update, context=None):  # noqa
        """Совместимость со старым именем: PTB-Update → значение шины."""
        try:
            message = update.message or update.channel_post
            if message is None:
                return
            payload = {
                "kind": "message" if update.message else "channel_post",
                "raw": message.to_dict(),
            }
            await self.handle_update(payload)
        except Exception as e:
            print('upd_on_message error: ', e)

    async def upd_on_edited_message(self, update: Update, context=None):  # noqa
        try:
            message = update.edited_message or update.edited_channel_post
            if message is None:
                return
            payload = {
                "kind": "edited_message" if update.edited_message else "edited_channel_post",
                "raw": message.to_dict(),
            }
            await self.handle_update(payload)
        except Exception as e:
            print(f'upd_on_edited_message error: {e}')

    async def process_edit_message(self, message: telegram.Message, source_link: DataTypes.ChatLink):
        message_link = self.cog.db.get_message_link(
            message_id=message.message_id,
            mess_type='telegram',
            chat_link_id=source_link.id,
        )
        if message_link is None:
            return
        asyncio.create_task(self.process_edited_message(message, source_link, message_link))

    async def process_edited_message(
            self,
            message: telegram.Message,
            source_link: DataTypes.ChatLink,
            message_link: DataTypes.MessageLink,
    ) -> None:
        """Новый текст — в Discord (вебхуком) и в остальные TG-чаты связки."""
        content, reply_block = await self.cog.get_content(
            message, source_link, for_telegram=True
        )

        text = reply_block + content

        # --- Telegram-копии в других чатах ---
        for peer in self.cog.db.get_linked_telegram_peers(source_link):
            peer_link = self.cog.db.get_peer_telegram_message_link(
                link_chat_id=peer.id,
                discord_message_id=message_link.discord_message_id,
            )

            if peer_link is not None:
                await self.edit_telegram_message(peer_link, text)

        # --- сообщение в Discord ---
        if message_link.discord_message_id:
            await self.cog.edit_webhook_message(
                source_link, message_link.discord_message_id, reply_block + content
            )

    async def process_album(self, source_link: DataTypes.ChatLink, group_id: int):
        await asyncio.sleep(1)

        messages = self.albums.pop(group_id, [])
        self.album_tasks.pop(group_id, None)

        files_dc = []
        for message in messages:
            file = await self._get_file(message=message)
            if file:
                files_dc.append(file)

        dc_msg = await self.cog.send_webhook_message(source_link, messages, files_dc, delete_files=True)
        dc_msg_id = dc_msg.id if dc_msg else None

        for peer in self.cog.db.get_linked_telegram_peers(source_link):
            files_tg = []
            for message in messages:
                file = await self._get_file(message=message)
                if file:
                    files_tg.append(file)
            try:
                await self.send_telegram_to_telegram(source_link, peer, messages, files_tg, dc_msg_id)
            except Exception as e:
                print(f'send_telegram_to_telegram (album) error (peer={peer.id}): {e}')

    async def send_repeater_message(self, chat_link: DataTypes.ChatLink, message: discord.Message):
        try:
            bot, replaced = self.get_repeater(chat_link, message.author.id)
            files_path = await self.save_discord_attachments(message)
            if files_path:
                replaced = True

            text = await self.get_text(message, have_title=replaced)

            reply_parameters = None
            if message.reference and message.reference.message_id:
                # Копия ищется в целевом чате: у одного сообщения в каждом
                # TG-чате свой message_id.
                tg_reply_id = self.cog.db.get_peer_telegram_message_id(
                    link_chat_id=chat_link.id,
                    discord_message_id=message.reference.message_id,
                )

                if tg_reply_id:
                    # Для ответа из Discord текст в базе хранится в HTML-виде
                    # (он же уходит в Telegram), поэтому цитату не ставим —
                    # только обычный reply_to.
                    reply_parameters = SimpleNamespace(
                        message_id=tg_reply_id,
                        allow_sending_without_reply=True,
                        quote=None,
                        quote_entities=None,
                    )

            message_thread_id = chat_link.telegram_topic_id if chat_link.telegram_topic_id and chat_link.telegram_topic_id > 0 else None

            if not files_path:
                tg_message = await bot.send_message(
                    chat_id=chat_link.telegram_chat_id,
                    message_thread_id=message_thread_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_parameters=reply_parameters
                )
                self.add_entities(tg_message)  # noqa

                ozernik = self.cog.db.get_user_by_discord_id(message.author.id)
                self.cog.db.add_message_link(
                    user_id=ozernik.id,
                    link_chat_id=chat_link.id,
                    discord_message_id=message.id,
                    telegram_message_id=tg_message.id,
                    text=tg_message.text or tg_message.caption,
                    repeater_id=bot.id,
                )
            else:
                tg_messages = await self.send_media_files(
                    bot=bot,
                    chat_id=chat_link.telegram_chat_id,
                    message_thread_id=message_thread_id,
                    files_path=files_path,
                    text=text,
                    parse_mode="HTML",
                    reply_parameters=reply_parameters
                )

                for tg_message in tg_messages:
                    self.add_entities(tg_message)  # noqa

                    ozernik = self.cog.db.get_user_by_discord_id(message.author.id)
                    self.cog.db.add_message_link(
                        user_id=ozernik.id,
                        link_chat_id=chat_link.id,
                        discord_message_id=message.id,
                        telegram_message_id=tg_message.id,
                        text=tg_message.text or tg_message.caption,
                        repeater_id=bot.id,
                    )
        except Exception as e:
            print('send_repeater_message error: ', e)

    async def send_main_bot_message(self, chat_link: DataTypes.ChatLink, message: discord.Message):
        try:
            bot: TelegramSender = self.sender
            files_path = await self.save_discord_attachments(message)
            text = await self.get_text(message)

            reply_parameters = None
            if message.reference and message.reference.message_id:
                # Копия ищется в целевом чате: у одного сообщения в каждом
                # TG-чате свой message_id.
                tg_reply_id = self.cog.db.get_peer_telegram_message_id(
                    link_chat_id=chat_link.id,
                    discord_message_id=message.reference.message_id,
                )

                if tg_reply_id:
                    # Для ответа из Discord текст в базе хранится в HTML-виде
                    # (он же уходит в Telegram), поэтому цитату не ставим —
                    # только обычный reply_to.
                    reply_parameters = SimpleNamespace(
                        message_id=tg_reply_id,
                        allow_sending_without_reply=True,
                        quote=None,
                        quote_entities=None,
                    )

            message_thread_id = chat_link.telegram_topic_id if chat_link.telegram_topic_id and chat_link.telegram_topic_id > 0 else None

            if not files_path:
                tg_message = await bot.send_message(
                    chat_id=chat_link.telegram_chat_id,
                    message_thread_id=message_thread_id,
                    text=text,
                    parse_mode="HTML",
                    disable_web_page_preview=True,
                    reply_parameters=reply_parameters
                )
                self.add_entities(tg_message)  # noqa

                ozernik = self.cog.db.get_user_by_discord_id(message.author.id)
                self.cog.db.add_message_link(
                    user_id=ozernik.id,
                    link_chat_id=chat_link.id,
                    discord_message_id=message.id,
                    telegram_message_id=tg_message.id,
                    text=tg_message.text or tg_message.caption,
                    repeater_id=bot.id,
                )
            else:
                tg_messages = await self.send_media_files(
                    bot=bot,
                    chat_id=chat_link.telegram_chat_id,
                    message_thread_id=message_thread_id,
                    files_path=files_path,
                    text=text,
                    parse_mode="HTML",
                    reply_parameters=reply_parameters
                )

                for tg_message in tg_messages:
                    self.add_entities(tg_message)  # noqa

                    ozernik = self.cog.db.get_user_by_discord_id(message.author.id)
                    self.cog.db.add_message_link(
                        user_id=ozernik.id,
                        link_chat_id=chat_link.id,
                        discord_message_id=message.id,
                        telegram_message_id=tg_message.id,
                        text=tg_message.text or tg_message.caption,
                        repeater_id=bot.id,
                    )
        except Exception as e:
            print('send_main_bot_message error:', e)

    async def send_users_bot_message(self, chat_id: int):
        pass

    def setup_handlers(self):
        """Больше не нужен: входящие приходят через шину, а не через PTB-хендлеры."""

    async def _load_bot_ids(self) -> None:
        """Забирает id ботов из collibri-tg, чтобы не пересылать свои сообщения."""
        try:
            stats = await asyncio.to_thread(TransportBridge.get().tg_stats)
            bots = stats.get("bots") or {}
            self._own_bot_ids = {
                int(info["bot_id"])
                for info in bots.values()
                if isinstance(info, dict) and info.get("bot_id")
            }
            print(f'[bridge] id ботов из collibri-tg: {sorted(self._own_bot_ids)}')
        except Exception as e:
            print(f'[bridge] не удалось узнать id ботов через collibri-tg: {e}')

    def _load_cursor(self) -> None:
        cursor = data.link_cursor
        self._cursor = int(cursor) if cursor is not None else None

    def _save_cursor(self, cursor: int, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._cursor_saved_at < 5:
            return
        if cursor == self._cursor and not force:
            return
        self._cursor = cursor
        self._cursor_saved_at = now
        try:
            data.link_cursor = cursor
        except Exception as e:
            print(f'[bridge] не удалось сохранить курсор шины: {e}')

    async def _watch(self, client, since: int) -> dict:
        """События только главного бота; старый клиент без bot= — общий поток."""
        try:
            return await asyncio.to_thread(
                client.watch_updates, since=since, limit=100, bot="main"
            )
        except TypeError:
            # collibri-tg старее версии с отдельным топиком на бота.
            result = await asyncio.to_thread(
                client.watch_updates, since=since, limit=100
            )
            result["events"] = [
                event for event in (result.get("events") or [])
                if (event.get("payload") or {}).get("bot") == "main"
            ]
            return result

    async def _poll_once(self) -> set[int]:
        """Забирает свежие события telegram.update. Возвращает id обработанных."""
        client = TransportBridge.get().tg

        if self._cursor is None:
            # Курсора ещё нет: начинаем с самого свежего события, иначе при
            # первом запуске перелистаем весь буфер шины и продублируем чаты.
            # Курсор общий для всех топиков шины (id событий единая нумерация),
            # поэтому берём newest из общей сводки, а не из отфильтрованной пачки.
            try:
                summary = await asyncio.to_thread(TransportBridge.get().link.summary)
                newest = int((summary.get("events") or summary).get("newest") or 0)
            except Exception as e:
                print(f'[bridge] не удалось прочитать состояние шины: {e}')
                newest = 0
            self._save_cursor(newest, force=True)

        result = await self._watch(client, self._cursor)

        newest = int(result.get("newest") or 0)
        if newest < (self._cursor or 0):
            # Ядро перезапустилось и обнулило нумерацию событий.
            print(f'[bridge] шина перезапущена: курсор {self._cursor} > newest {newest}, начинаю заново')
            self._cursor = 0
            result = await self._watch(client, 0)

        if result.get("dropped"):
            print('[bridge] часть событий telegram.update потеряна: мост опрашивал шину реже, чем она переполнялась')

        events = result.get("events") or []
        handled: set[int] = set()

        for event in events:
            payload = event.get("payload") or {}
            # Подписка на telegram.update.main уже отсекает чужих ботов;
            # проверка оставлена на случай старого топика/смешанного потока.
            if payload.get("bot") != "main":
                continue
            try:
                await self.handle_update(payload)
                handled.add(event.get("id"))
            except Exception as e:
                print(f'[bridge] ошибка обработки telegram.update {event.get("id")}: {e}')

        self._save_cursor(int(result.get("cursor") or self._cursor or 0),
                          force=bool(events))
        return handled

    async def _poll_loop(self) -> None:
        print('[bridge] слушаю события telegram.update из шины Collibri')
        while not self._stopped:
            try:
                await self._poll_once()
            except Exception as e:
                print(f'[bridge] ошибка опроса шины: {e}')
            await asyncio.sleep(0.7)

    async def start(self):
        self._stopped = False
        self._load_cursor()
        await self._load_bot_ids()
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._stopped = True
        task, self._poll_task = self._poll_task, None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task


async def setup(bot):
    await bot.add_cog(Bridge(bot))
    pass
