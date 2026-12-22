# burr-chat

Чат-приложение на [Apache Burr](https://burr.apache.org/docs/) (state-machine
фреймворк) с веб-интерфейсом и двумя режимами общения:

- **Классический чат** — один ассистент отвечает на ваши сообщения.
- **Групповой чат** — несколько AI-собеседников с именами, характерами и
  счётчиками реплик ведут дискуссию между собой и с вами. Собеседники видят
  весь контекст, могут обращаться друг к другу и продолжать дискуссию без
  вашего участия.

## Возможности

- 🌐 **Веб-интерфейс** (FastAPI + vanilla JS, порт 9988): SSE-стриминг
  ответов, тёмная тема, адаптивная вёрстка.
- 👥 **Групповой чат**: карточки собеседников (авто-генерируемые имена и
  характеры, редактируемые в модалке), стартовые сообщения, счётчик реплик
  каждого, панель карточек в чате с подсветкой «печатающего», три режима
  выбора говорящего (LLM-диспетчер / по кругу / случайно).
- 📎 **Вложения**: фото, видео, PDF и текстовые файлы отправляются в модель
  (vision/multimodal).
- 🔍 **Веб-поиск** через self-hosted [SearXNG](https://docs.searxng.org/):
  результаты подмешиваются модели (и всем персонам группового чата).
- 🌍 **Мультиязычность**: русский, английский, румынский — язык чата
  определяется по первому сообщению.
- 💾 **Сессии** с персистентностью (SQLite), список, удаление (одиночное и
  массовое), восстановление истории.
- ⚙️ **Настройки**: модель, reasoning effort, лимиты контекста, системный
  промпт, параметры поиска — всё из UI.
- 🖥 **CLI-режим** для классического чата без браузера.

## Быстрый старт

```powershell
# 1. Клонировать и создать окружение
git clone <repo-url> burr-chat
cd burr-chat
python -m venv .venv
& .venv\Scripts\Activate.ps1        # Windows PowerShell
# source .venv/bin/activate          # Linux/macOS

# 2. Установить зависимости
pip install -e .

# 3. Настроить окружение (опционально, есть дефолты)
$env:LLM_BASE_URL = "http://your-llm-server:9000/v1"
$env:LLM_MODEL = "your-model"
$env:SEARXNG_URL = "http://your-searxng:8081"

# 4. Запустить веб-сервер
python app.py
# откройте http://127.0.0.1:9988
```

CLI-режим: `python app.py --cli`.

## Конфигурация

Все настройки — через переменные окружения (дефолты в
[`src/burr_chat/config.py`](src/burr_chat/config.py)):

| Переменная | Дефолт | Описание |
|---|---|---|
| `LLM_BASE_URL` | `http://192.168.0.155:9000/v1` | OpenAI-совместимый сервер |
| `LLM_MODEL` | `qwen3.8-flash-...` | Имя модели |
| `LLM_API_KEY` | `none` | API-ключ |
| `LLM_REASONING_EFFORT` | `medium` | none/low/medium/high |
| `LLM_MAX_CONTEXT_TURNS` | `20` | Ходов в контексте |
| `LLM_MAX_OUTPUT_TOKENS` | `25000` | Лимит длины ответа |
| `WEB_HOST` / `WEB_PORT` | `127.0.0.1` / `9988` | Адрес веб-сервера |
| `SEARXNG_URL` | `http://192.168.0.155:8081` | Инстанс SearXNG (пусто = поиск выкл.) |
| `SEARCH_MAX_RESULTS` | `10` | Результатов на запрос |
| `MAX_ATTACHMENT_MB` | `25` | Лимит вложений хода |
| `MAX_UPLOAD_MB` | `100` | Лимит загрузки файла |
| `GROUP_DEFAULT_COUNTER` | `10` | Счётчик реплик персоны по умолчанию |
| `GROUP_MAX_MESSAGES_PER_TURN` | `40` | Кап реплик за ход |
| `SESSIONS_DB` | `burr_sessions.sqlite` | База сессий |
| `UPLOADS_DIR` | `uploads` | Директория загрузок |

Настройки «качества модели» (модель, effort, лимиты, поиск) меняются
также из UI (⚙️) без перезапуска.

## Архитектура

```
src/burr_chat/
  config.py        Settings (frozen dataclass) + from_env()
  llm.py           ChatClient Protocol + OpenAI-реализация, сборка сообщений
  personas.py      Карточки собеседников, генератор имён/характеров
  application.py   Burr-граф: actions, transitions, фабрики приложений
  search.py        SearXNG-провайдер веб-поиска
  cli.py           CLI-цикл
  web/             FastAPI: роутеры, SSE, сессии, загрузки, статика
```

Подробности — в [`AGENTS.md`](AGENTS.md) (архитектура, конвенции, известные
баги Burr и обходы). Документация самого Burr 0.43.0 (проверенная запуском)
— в [`docs/`](docs/), исполняемые примеры — в [`examples/`](examples/).

## Разработка

```powershell
# Линтинг и форматирование (обязательно перед коммитом)
python -m ruff check src app.py
python -m ruff format src

# Проверка документации Burr
python docs/verify.py

# Сборка сайта документации (локально, для просмотра)
python tools/build_docs_site.py
# откройте _site/index.html в браузере
```

См. также чек-лист в [`AGENTS.md`](AGENTS.md) и
[`CONTRIBUTING.md`](CONTRIBUTING.md) (как вносить вклад).

## Документация сайта

Статический сайт документации собирается скриптом
[`tools/build_docs_site.py`](tools/build_docs_site.py) из markdown-файлов
(`README.md`, `AGENTS.md`, `docs/*.md`) и публикуется через GitHub Pages
(workflow [`.github/workflows/docs.yml`](.github/workflows/docs.yml)).
После мержа в `main` сайт будет доступен по адресу
`https://maximdehtear.github.io/burr-chat/`.

## Лицензия

MIT (см. [LICENSE](LICENSE)). Использует [Apache Burr](https://github.com/apache/burr)
(Apache 2.0).
