# Ozernik Discord Bot

Ozernik is a custom Discord bot developed exclusively for the [Озёрники](https://discord.com/invite/VjtB5CQ) server.

## Important Notice

This bot is specifically designed for the Озёрники server and may not function correctly on other servers.

## Features

- **Voice Channel Management**: Allows authorized users to rename voice channels.
- **Role Management**: Facilitates the transfer of duelist roles between members.

## Prerequisites

- Python 3.8 or higher
- All required Python packages are listed in `requirements.txt`.

## Installation and Setup

1. **Clone the repository**:

   ```bash
   git clone https://github.com/Berej/ozernik.git
   ```

2. **Navigate to the project directory**:

   ```bash
   cd ozernik
   ```

3. **Create a virtual environment**:

   ```bash
   python -m venv .venv
   ```

4. **Activate the virtual environment**:

   - On Windows:

     ```bash
     .venv\Scripts\activate
     ```

   - On Unix or MacOS:

     ```bash
     source .venv/bin/activate
     ```

5. **Install the required packages**:

   ```bash
   pip install -r requirements.txt
   ```

   or

   ```bash
   python3 -m pip install -r requirements.txt
   ```

6. **Configure the bot**:

   - Create `token.txt` and place your bot token!
7. **Run the bot**:

   ```bash
   python bot.py
   ```

## Внешнее хранилище (Collibri)

Под панелью Collibri рядом может работать модуль `collibri-storage`: архивы
бэкапов уходят в приватный GitHub-репозиторий и переживают потерю хоста.

- После `/backup` и ежедневного бэкапа zip дополнительно выгружается в
  `ozernik/backups/`; хранятся последние 7 архивов.
- `/storage_list` — список архивов в хранилище.
- `/restore_storage [архив]` — восстановить базы и перезапустить бота.
- При старте, если локальной `database.db` нет (свежий контейнер), бот сам
  скачивает последний архив и раскладывает файлы до подключения к Discord.
- Если хранилища рядом нет или оно недоступно, бэкап и бот работают как
  раньше: ошибки хранилища не ломают основной сценарий.

Файлы `storage_client.py` и `storage_backup.py` — переиспользуемые: их можно
скопировать в любой другой модуль Collibri (см. README `collibri-storage`).

## Мост Discord ⇄ Telegram через соседние транспорты

Мост в `modules/bridge/bridge.py` больше не держит Telegram-соединение сам.
Под панелью Collibri он работает через два соседних модуля-транспорта:

- `collibri-tg` — приём апдейтов Telegram (события `telegram.update` в шине)
  и отправка текста/медиа (`/send`, `/send_media`, `/file`);
- `collibri-ds` — отправка сообщений в Discord вебхуком (`/send_webhook`).

Поэтому в `module.yaml` у Озерника прописаны `requires: [collibri-tg,
collibri-ds]` (без них он не запустится), а Telegram-токены переехали в
окружение `collibri-tg`: `TG_BOT_MAIN`, `TG_BOT_REPEATER_1`,
`TG_BOT_REPEATER_2`. Токен Discord для самого Озерника (`DISCORD_TOKEN_MAIN`)
нужен по-прежнему — на нём работают команды, карма и РСН.

Что транспорт пока не умеет, поэтому в мосте отключено или упрощено:

- правка сообщений в Telegram (editMessageText/Caption) — не выполняется,
  в лог пишется предупреждение;
- создание тем форума (`/bridge_create_thread`) — команда отключается с
  подсказкой создать тему вручную;
- проверка членства и прав ботов (`getChatMember`) — проверяется только
  доступность чата через `/chat/<id>`;
- отправка альбома одним сообщением (sendMediaGroup) — файлы уходят
  по одному через `/send_media`;
- правка сообщения вебхука в Discord: `/edit` у `collibri-ds` умеет править
  только сообщения бота, поэтому правки сообщений моста могут не проходить.

## License

This project is licensed under the GPL-3.0 License.
