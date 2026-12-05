"""
Бот как модуль: управляемый запуск и остановка из обёртки.

Зачем: точка входа (bot.py, веб-обёртка, тест) не должна знать внутренности
бота — она создаёт раннер и просит его запустить. Отсюда же берутся статус
и корректная остановка.

Пример:

    runner = BotRunner()
    await runner.start()          # запуск в фоне, не блокирует
    runner.snapshot()             # статус для веб-интерфейса
    await runner.stop()           # корректная остановка

Или простое блокирующее исполнение (как раньше):

    await BotRunner().run_forever()
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
import time
import traceback
from dataclasses import dataclass, field

# Коды выхода. Согласованы с панелью-раннером (vrng-bot): она считает
# 0 штатным завершением и не воскрешает модуль, а любой ненулевой — падением
# и перезапускает его (до supervisor.max_restarts раз). Значения ставит
# panel.py по команде .bot_shutdown / .bot_restart.
EXIT_OK = 0
EXIT_START_FAILED = 1
EXIT_RESTART = 75

# Пауза перед перезапуском: Discord держит сессию ещё пару секунд после закрытия.
RESTART_DELAY = 5.0


@dataclass
class BotState:
    """Снимок состояния бота для обёртки/веб-интерфейса."""

    running: bool = False
    ready: bool = False
    user: str | None = None
    user_id: int | None = None
    guild: str | None = None
    guild_id: int | None = None
    guilds: int = 0
    latency_ms: int | None = None
    started_at: float | None = None
    uptime_seconds: int | None = None
    last_error: str | None = None
    exit_code: int = 0

    def as_dict(self) -> dict:
        return {
            'running': self.running,
            'ready': self.ready,
            'user': self.user,
            'user_id': self.user_id,
            'guild': self.guild,
            'guild_id': self.guild_id,
            'guilds': self.guilds,
            'latency_ms': self.latency_ms,
            'started_at': self.started_at,
            'uptime_seconds': self.uptime_seconds,
            'last_error': self.last_error,
            'exit_code': self.exit_code,
        }


class BotRunner:
    """
    Владеет жизненным циклом бота: создать → запустить → остановить.

    Один экземпляр создаёт один `OzernikiBot`. Повторный `start()` после
    `stop()` создаёт бота заново: discord.py не поддерживает повторный вход
    того же экземпляра после закрытия.

    Ошибки не пробрасываются наружу: обёртка не должна падать вместе с ботом,
    а состояние и текст последней ошибки видны в `snapshot()`.
    """

    def __init__(self, token: str | None = None) -> None:
        self._token = token
        self._bot = None
        self._task: asyncio.Task | None = None
        self._started_at: float | None = None
        self._last_error: str | None = None
        self._exit_code: int = 0

    # ---------- свойства ----------

    @property
    def bot(self):
        """Живой экземпляр бота или None (для доступа из обёртки)."""
        return self._bot

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    # ---------- запуск ----------

    async def start(self) -> bool:
        """
        Запускает бота в фоне и ждёт, пока он подключится (не дольше 60 с).

        Возвращает True, если задача запущена. Готовность бота проверяется
        отдельно по `snapshot()['ready']`: подключение к Discord может занять
        несколько секунд после старта.
        """
        if self.running:
            return True

        token = self._token or self._resolve_token()

        if not token:
            self._last_error = "не найден токен Discord (DISCORD_TOKEN_MAIN)"
            print(f"[runner] {self._last_error}")
            return False

        from bot import OzernikiBot

        self._bot = OzernikiBot()
        self._started_at = time.time()
        self._last_error = None

        self._task = asyncio.create_task(
            self._run(token), name='ozerniki-bot'
        )

        # Даём боту время подключиться: обёртке обычно нужен рабочий статус.
        for _ in range(60):
            if self.running and getattr(self._bot, 'ready', False):
                return True

            if self._task.done():
                return False

            await asyncio.sleep(1)

        return self.running

    async def _run(self, token: str) -> None:
        """Тело фоновой задачи: полный цикл жизни бота."""
        try:
            async with self._bot:
                await self._bot.start(token)

        except asyncio.CancelledError:
            raise

        except Exception as e:
            self._last_error = f"{type(e).__name__}: {e}"
            print(f"[runner] бот остановился с ошибкой: {self._last_error}")
            print(traceback.format_exc())

        finally:
            self._exit_code = int(getattr(self._bot, 'exit_code', 0) or 0)

    def _resolve_token(self) -> str | None:
        try:
            from config import DISCORD_TOKEN_MAIN
            return DISCORD_TOKEN_MAIN
        except Exception as e:
            self._last_error = f"не удалось прочитать токен из config: {e}"
            return None

    # ---------- остановка ----------

    async def stop(self, timeout: float = 30.0) -> None:
        """Корректно закрывает бота и ждёт завершения задачи."""
        bot = self._bot

        if bot is not None:
            with contextlib.suppress(Exception):
                if not bot.is_closed():
                    await bot.close()

        if self._task is not None and not self._task.done():
            self._task.cancel()

            with contextlib.suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(self._task, timeout=timeout)

        self._task = None

    # ---------- блокирующий режим ----------

    async def run_forever(self) -> int:
        """
        Запускает бота и ждёт завершения (поведение прежнего bot.py).

        Возвращает код выхода процесса. Его ставит panel.py по команде
        .bot_shutdown / .bot_restart, и смысл зависит от того, кто следит
        за процессом — см. _exit_code() в panel.py.
        """
        if not await self.start():
            return EXIT_START_FAILED

        started_at = time.time()

        try:
            await self._task
        except asyncio.CancelledError:
            pass

        # Пауза перед перезапуском: Discord ещё держит сессию пару секунд,
        # и без неё новый логин может получить лишний RESUME/лимит.
        code = self._exit_code

        if code == EXIT_RESTART:
            uptime = time.time() - started_at
            print(f'[runner] перезапуск (uptime {uptime:.0f}s, пауза {RESTART_DELAY}s)', flush=True)
            await asyncio.sleep(RESTART_DELAY)

        return code

    # ---------- статус ----------

    def snapshot(self) -> dict:
        """Состояние для веб-интерфейса: всегда безопасно вызывать."""
        state = BotState(
            running=self.running,
            started_at=self._started_at,
            last_error=self._last_error,
            exit_code=self._exit_code,
        )

        if self._started_at:
            state.uptime_seconds = int(time.time() - self._started_at)

        bot = self._bot

        if bot is not None:
            try:
                state.ready = bool(getattr(bot, 'ready', False))
                state.user = str(bot.user) if bot.user else None
                state.user_id = bot.user.id if bot.user else None
                state.guilds = len(bot.guilds)

                guild = getattr(bot, 'guild', None)
                if guild is not None:
                    state.guild = guild.name
                    state.guild_id = guild.id

                if bot.latency and bot.latency > 0:
                    state.latency_ms = int(bot.latency * 1000)

            except Exception as e:
                state.last_error = f"ошибка чтения статуса: {e}"

        return state.as_dict()
