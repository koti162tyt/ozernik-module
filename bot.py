# main.py

import asyncio
import importlib
import pkgutil
import sys
import os
import traceback
from datetime import timedelta, timezone
from typing import Any

import discord
from colorama import Fore, Style, init
from discord.ext import commands
from discord.ext.commands import Context, errors
from discord.ext.commands._types import BotT

from config import config, DISCORD_TOKEN_MAIN

from runner import BotRunner
from utilities import Database, DataTypes

init()


GUILD_ID = config.GUILD_ID
MODULES_FOLDER = "modules"

MOSCOW_TZ = timezone(timedelta(hours=3))


class OzernikiBot(commands.Bot):

    # ---------- ИНИЦИАЛИЗАЦИЯ -----------

    def __init__(self) -> None:
        self.ready = False
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True

        super().__init__(
            command_prefix=".",
            intents=intents,
        )

        self.moscow_tz = MOSCOW_TZ
        self.modules_folder = MODULES_FOLDER
        self.found_modules: set[str] = set()

        self.db = Database()

    async def setup_hook(self) -> None:
        """
        Выполняется один раз при запуске бота,
        до события on_ready.
        """
        self.discover_modules()
        await self.load_configured_extensions()

        guild = discord.Object(id=GUILD_ID)

        # Копирует глобально объявленные команды
        # в конкретный сервер для быстрой синхронизации.
        self.tree.copy_global_to(guild=guild)

        real_guild = self.get_guild(GUILD_ID)

        if real_guild is None:
            print(
                Fore.RED
                + f"[WARN] Бот не видит сервер {GUILD_ID}. Проверь, что он приглашён "
                  f"именно на этот сервер со scope 'bot applications.commands'."
                + Style.RESET_ALL
            )

        try:
            synced = await self.tree.sync(guild=guild)

        except discord.Forbidden as e:
            print(
                Fore.RED
                + f"[ERROR] Не удалось синхронизировать команды для {GUILD_ID}: {e}\n"
                  f"        Пригласи бота заново по ссылке:\n"
                  f"        https://discord.com/api/oauth2/authorize"
                  f"?client_id={self.application_id}&permissions=8"
                  f"&scope=bot%20applications.commands"
                + Style.RESET_ALL
            )

        except Exception as e:
            print(Fore.RED + f"[ERROR] tree.sync failed: {e}" + Style.RESET_ALL)

        else:
            print(f"Slash-команды синхронизированы для сервера {GUILD_ID}: {len(synced)} шт.")

    async def close(self) -> None:
        """
        Закрывает ресурсы перед остановкой бота.
        """
        # Например:
        # self.database.close_()

        await super().close()

    def discover_modules(self) -> None:
        """
        Находит модули-расширения в пакете modules и добавляет новые в конфигурацию.

        Ищет через систему импорта Python (pkgutil), а не по пути к папке: Python ищет пакет
        там же, откуда потом его грузит load_extension, — найденное и загружаемое совпадают.
        Кейс 2026-10-24: поиск шёл по относительному пути "modules" от папки запуска; под
        systemd это была другая папка (старая копия бота) — карма, РСН и Зал славы «не находились».

        Модуль = файл <папка>/<имя>.py в папке-пакете (с __init__.py). Папки и файлы на «_»,
        вложенные пакеты (bridge/cogs) — не модули.

        Записи о не найденных модулях из config.json НЕ удаляются — load_configured_extensions
        пропускает их с предупреждением: ошибка поиска не должна стирать настройки.
        """
        self.found_modules = set()
        package = importlib.import_module(self.modules_folder)

        for folder in sorted(pkgutil.iter_modules(package.__path__), key=lambda info: info.name):
            if not folder.ispkg or folder.name.startswith("_"):
                continue

            subpackage = importlib.import_module(f"{self.modules_folder}.{folder.name}")

            for module in sorted(pkgutil.iter_modules(subpackage.__path__), key=lambda info: info.name):
                if module.ispkg or module.name.startswith("_"):
                    continue

                module_path = f"{self.modules_folder}.{folder.name}.{module.name}"
                self.found_modules.add(module_path)
                config.module_add(module_path)

    async def load_configured_extensions(self) -> None:
        """
        Загружает включённые расширения из config.MODULES.
        """
        for index, (module_path, loaded) in enumerate(
            config.MODULES.items(),
            start=1,
        ):
            module_name = module_path.rsplit(".", maxsplit=1)[-1]

            if module_path not in self.found_modules:
                print(
                    Fore.YELLOW
                    + f"{index}. [{module_name}] Модуль не найден — пропущен "
                      f"({module_path}; если его удалили, запись можно убрать из config.json)."
                    + Style.RESET_ALL
                )
                continue

            if not loaded:
                print(
                    Fore.YELLOW
                    + f"{index}. [{module_name}] Cog is disabled."
                    + Style.RESET_ALL
                )
                continue

            try:
                await self.load_extension(module_path)

            except Exception:
                tb = traceback.format_exc()

                print(
                    Fore.RED
                    + f'{index}. [{module_name}] Error loading Cog:\n{tb}'
                    + Style.RESET_ALL
                )

            else:
                print(
                    Fore.GREEN
                    + f"{index}. [{module_name}] Cog loaded successfully!"
                    + Style.RESET_ALL
                )

    # ---------- ЛОГИРОВАНИЕ -----------

    @staticmethod
    def print_error(source, error):
        tb = ''.join(
            traceback.format_exception(
                type(error),
                error,
                error.__traceback__
            )
        )

        print(f"Error in {source}:\n{tb}")

    async def on_error(self, event, *args, **kwargs) -> None:
        error = sys.exc_info()[1]

        self.print_error(event, error)

    # --------- ВСПОМОГАТЕЛЬНО ----------

    def db_ensure_user(self, user: discord.User) -> DataTypes.Ozernik | None:
        ozernik = self.db.get_user_by_discord_id(user.id)
        if ozernik is None:
            ozernik_id = self.db.add_user(discord_id=user.id)
            ozernik = self.db.get_user(ozernik_id)
        return ozernik

    @property
    def unix_time(self) -> int:
        return time.time()

    @property
    def guild(self):
        return self.get_guild(GUILD_ID)


bot = OzernikiBot()


@bot.command(name="sync")
async def sync_commands(ctx: commands.Context) -> None:
    """
    Пересобирает и заново синхронизирует слэш-команды с сервером GUILD_ID.

    Нужно, когда после смены GUILD_ID или переприглашения бота команды исчезли:
    перезапуск для этого больше не обязателен. Это префикс-команда (префикс "."),
    а префикс-команды не требуют регистрации в Discord.
    """
    is_owner = ctx.author.id in set(config.OWNERS_IDS or [])

    is_admin = (
        isinstance(ctx.author, discord.Member)
        and ctx.author.guild_permissions.administrator
    )

    if not (is_owner or is_admin):
        await ctx.reply("Только для владельцев бота или администраторов сервера.")
        return

    guild = discord.Object(id=GUILD_ID)

    if bot.get_guild(GUILD_ID) is None:
        print(
            Fore.RED
            + f"[sync] Бот не видит сервер {GUILD_ID} — синхронизация, скорее всего, "
              f"упадёт с 403. Проверь ID сервера и приглашение бота."
            + Style.RESET_ALL
        )

    bot.tree.copy_global_to(guild=guild)

    try:
        synced = await bot.tree.sync(guild=guild)

    except discord.Forbidden as e:
        await ctx.reply(
            f"Не удалось синхронизировать команды для {GUILD_ID}: {e}\n"
            f"Пригласи бота заново по ссылке со scope 'applications.commands':\n"
            f"https://discord.com/api/oauth2/authorize"
            f"?client_id={bot.application_id}&permissions=8&scope=bot%20applications.commands"
        )

    except Exception as e:
        await ctx.reply(f"tree.sync failed: {e}")

    else:
        print(f"[sync] Синхронизировано команд: {len(synced)} (сервер {GUILD_ID}).")
        await ctx.reply(f"Синхронизировано команд: {len(synced)} (сервер {GUILD_ID}).")


@bot.event
async def on_ready() -> None:
    """
    Может выполняться повторно после переподключения.
    """
    print(f"Login: {bot.user}")
    print(f"Timezone setup: {bot.moscow_tz}")

    if bot.guild is None:
        print(
            Fore.RED
            + f"[ERROR] Бот не видит сервер {GUILD_ID}: слэш-команды на нём "
              f"зарегистрированы не будут, а модули вроде karma_sistem будут падать.\n"
              f"        Проверь ID сервера и что бот приглашён именно на него "
              f"со scope 'bot applications.commands'.\n"
              f"        GUILD_ID берётся из config.json, а если файла нет — "
              f"из CONFIG_TEMPLATE в config.py (config.json лежит в .gitignore)."
            + Style.RESET_ALL
        )
    else:
        print(Fore.GREEN + f"[INFO] Сервер: {bot.guild.name} ({bot.guild.id})" + Style.RESET_ALL)

    print("Ready!")
    bot.ready = True


def _start_web_server(port: int | None = None) -> None:
    """
    Минимальный HTTP-сервер на порту платформы.

    Render (и подобные) дают порт в PORT и проверяют, что сервис его открыл.
    Без этого в логе «No open ports detected» и сервис считается незапущенным,
    хотя бот работает. Discord-боту этот порт не нужен — он нужен платформе.

    Под панелью-раннером порт занят ею, поэтому app.py эту функцию не вызывает.
    """
    if port is None:
        raw = os.getenv("PORT")
        port = int(raw) if raw and raw.isdigit() else None

    if not port:
        return

    def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        async def respond() -> None:
            try:
                await reader.read(1024)
                body = b'{"status":"ok"}'
                writer.write(
                    b"HTTP/1.1 200 OK\r\n"
                    b"Content-Type: application/json\r\n"
                    b"Content-Length: " + str(len(body)).encode() + b"\r\n"
                    b"Connection: close\r\n\r\n" + body
                )
                await writer.drain()
            except Exception:
                pass
            finally:
                writer.close()

        asyncio.create_task(respond())

    async def serve() -> None:
        try:
            server = await asyncio.start_server(handle, "0.0.0.0", int(port))
            print(f"[web] health-сервер слушает порт {port}.")
            async with server:
                await server.serve_forever()
        except Exception as e:
            print(f"[web] не удалось открыть порт {port}: {e}")

    asyncio.create_task(serve())


def _start_self_ping() -> None:
    """
    Пингует собственный внешний URL, чтобы бесплатный инстанс Render не засыпал.

    Render гасит бесплатный веб-сервис после ~15 минут без входящих запросов,
    и бот «просыпается» только когда кто-то придёт. Признак в логе — блок
    «Detected service running on port» и старт заново.

    Важно: пинговать надо ВНЕШНИЙ адрес (RENDER_EXTERNAL_URL), а не localhost —
    запрос к 127.0.0.1 не проходит через балансировщик и не считается активностью.
    """
    url = os.getenv("SELF_PING_URL") or os.getenv("RENDER_EXTERNAL_URL")

    if not url:
        return

    if not url.startswith("http"):
        url = "https://" + url

    url = url.rstrip("/") + "/health"

    async def loop() -> None:
        # Даём сервису подняться, чтобы первый пинг не ушёл в пустоту.
        await asyncio.sleep(60)

        try:
            import aiohttp
        except ImportError:
            print("[self-ping] aiohttp не установлен — self-ping отключён.")
            return

        async with aiohttp.ClientSession() as session:
            while True:
                try:
                    async with session.get(
                        url, timeout=aiohttp.ClientTimeout(total=30)
                    ) as response:
                        print(f"[self-ping] {url} → {response.status}")

                except Exception as e:
                    print(f"[self-ping] ошибка запроса: {e}")

                await asyncio.sleep(600)

    asyncio.create_task(loop())


async def main() -> int:
    """
    Точка входа по умолчанию: бот + health-сервер + self-ping.

    Логика запуска вынесена в runner.BotRunner, поэтому то же самое умеет
    любая обёртка (веб-интерфейс): создать раннер, вызвать start(), читать
    snapshot(), вызывать stop(). Здесь используется блокирующий режим.
    """
    _start_web_server()
    _start_self_ping()

    runner = BotRunner(token=DISCORD_TOKEN_MAIN)

    return await runner.run_forever()


if __name__ == "__main__":
    # Прямой запуск `python bot.py` оставлен для совместимости и для Render,
    # где команда старта задана в панели сервиса. Через панель-раннер модуль
    # стартует из app.py — он же решает, нужны ли health и self-ping.
    #
    # Код выхода задаёт panel.py (.bot_shutdown / .bot_restart); смысл кодов
    # зависит от того, кто следит за процессом — см. _exit_code() в panel.py.
    sys.exit(asyncio.run(main()))