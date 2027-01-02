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

- `collibri-tg` — приём апдейтов Telegram (события `telegram.update.<бот>` в шине)
  и отправка текста/медиа (`/send`, `/send_media`, `/send_media_group`, `/edit`,
  `/forum_topic`, `/file`, `/chat/<id>/member/<uid>`, `/user/<id>/photos`);
- `collibri-ds` — отправка и правка сообщений в Discord вебхуком
  (`/send_webhook`, `/edit`, `/delete`).

Поэтому в `module.yaml` у Озерника прописаны `requires: [collibri-tg,
collibri-ds]` (без них он не запустится), а Telegram-токены переехали в
окружение `collibri-tg`: `TG_BOT_MAIN`, `TG_BOT_REPEATER_1`,
`TG_BOT_REPEATER_2`. Токен Discord для самого Озерника (`DISCORD_TOKEN_MAIN`)
нужен по-прежнему — на нём работают команды, карма и РСН.

Подключено через транспорт: цитаты `quote`/`quote_entities` в ответах, правка
текста и подписи сообщений Telegram, создание тем форума
(`/bridge_create_thread`), проверка членства и прав ботов (`getChatMember`),
отправка альбома одним сообщением (`sendMediaGroup`) и правка сообщений
вебхука в Discord.

## История

Краткие записи о законченных доработках (что сделано, как проверить, ограничения).

- **Тесты: старый мост и коды выхода** (`00f00ae`). Ожидания приведены к текущему
  поведению: `bridge_main.setup()` отключён, перезапуск — код 75, выключение — 64
  без панели и 0 под панелью. Проверка: `python -m pytest tests/test_old_bridge.py tests/test_panel.py -q`.
  Ограничение: сами тесты старого моста (cogs/) остались, он только архив.
- **Мост через транспорты: новые возможности** (`da5549a`). Подключены
  `quote`/`quote_entities`, `edit`, `forum_topic`, `chat_member`,
  `send_media_group` и правка вебхуков (`webhook=True`). Проверка: `python -m pytest tests -q`.
  Ограничение: аватар Telegram и цитата для ответов из Discord не подключаются
  (вебхук ждёт URL; текст в базе в HTML-виде).
- **Мост: приём Telegram через collibri-tg** (`8cf4178`). PTB-приложения убраны,
  входящие из шины `telegram.update.main`, отправка через `collibri-tg` и
  `collibri-ds`, в `module.yaml` — `requires`. Проверка: `python -m pytest tests -q`.
  Ограничение: Telegram-токены теперь живут у `collibri-tg`; значения в репозиторий
  не пишутся, только имена переменных.

## License

This project is licensed under the GPL-3.0 License.
