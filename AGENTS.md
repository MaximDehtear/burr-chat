# AGENTS.md — руководство для AI-агентов и разработчиков

Этот файл — единая точка входа для любого агента (или человека), который будет
работать с кодовой базой `burr-chat`. Здесь описаны архитектура, конвенции,
команды и «грабли», которые уже были найдены и обойдены.

## Что это за проект

**burr-chat** — чат-приложение на [Apache Burr](https://burr.apache.org/docs/)
(state-machine фреймворк, версия **0.43.0**) с двумя режимами:

1. **Классический чат** — один ассистент отвечает на сообщения пользователя.
2. **Групповой чат** — несколько AI-собеседников (персон) с именами,
   характерами и счётчиками реплик ведут дискуссию между собой и с
   пользователем.

Интерфейс: FastAPI + vanilla JS (SSE-стриминг), CLI-режим через `--cli`.

## Структура проекта

```
app.py                  — тонкий shim: sys.path.insert(src) + main()
pyproject.toml          — setuptools src-layout, ruff, скрипт burr-chat
src/burr_chat/
  config.py             — Settings (frozen dataclass) + from_env() + validate_runtime()
  llm.py                — ChatClient Protocol, OpenAIChatClient, build_messages,
                          build_group_messages, detect_chat_language, attachment encoding
  personas.py           — Persona (frozen dataclass), генератор имён/характеров
  application.py        — Burr actions (read_prompt, call_llm, stream_llm, stream_group,
                          finish), transitions, build_application, build_streaming_application
  search.py             — SearXNG-провайдер веб-поиска (SearchProvider Protocol)
  cli.py                — CLI-цикл ввода-вывода
  __main__.py           — точка входа: веб-сервер или CLI
  web/
    app.py              — FastAPI factory (create_app), SSE-стриминг, роутеры
    sessions.py         — SessionService поверх SQLitePersister
    storage.py          — UploadStore (загрузка файлов)
    templates/index.html
    static/app.js, markdown.js, style.css
docs/                   — локальная документация Apache Burr 0.43.0 (22 файла + verify.py)
examples/               — исполняемые примеры Burr (01..07)
```

## Команды

```powershell
# Активация окружения (Windows PowerShell)
& .venv\Scripts\Activate.ps1

# Веб-сервер (порт 9988 по умолчанию)
python app.py
# или
burr-chat

# CLI-режим
python app.py --cli

# Линтинг и форматирование (ОБЯЗАТЕЛЬНО перед коммитом)
python -m ruff check src app.py
python -m ruff format src

# Проверка документации Burr
python docs/verify.py
```

## Конвенции кода

- **Python 3.10+**, `from __future__ import annotations` везде.
- **Type hints** на всех публичных функциях и методах.
- **Ruff**: line-length 100, target py310, select `E,F,I,W,UP,B,SIM`.
  `ruff check` + `ruff format` должны проходить чисто.
- **Docstring-и на русском** в образовательном стиле: «зачем этот модуль»,
  «почему не иначе», объяснение концепций. Это осознанное требование
  владельца проекта — код должен учить.
- **Доменные исключения**: `ConfigError`, `LLMError`, `SearchError`,
  `UploadError`, `AttachmentTooLarge` — с `raise ... from exc`.
- **Логгеры на модуль**: `logger = logging.getLogger(__name__)`.
- **DI через параметр**, не через globals: `Settings` и `ChatClient`
  передаются в конструкторы/фабрики.
- **Frozen dataclasses** для конфигурации и доменных сущностей
  (`Settings`, `Persona`); мутация через `dataclasses.replace`.

## Архитектурные решения (важно не сломать)

### Burr 0.43.0 — известные баги и обходы

1. **`_run_call_var.get(dict)` в call_post**: default — ТИП dict, а не {}.
   В threadpool-потоке starlette contextvar=None → TypeError.
   **Обход**: весь Burr-стрим выполняется в ОДНОМ потоке через
   `asyncio.to_thread(worker)` + `asyncio.Queue` → async SSE-генератор
   (`web/app.py`, функция `send_message`).

2. **`SQLitePersister.load()` возвращает ОБЫЧНЫЙ dict** (не PersistedStateData):
   `persisted["state"]` — объект State с `.get_all()`.
   **Обход**: хелпер `_extract_state()` в `web/sessions.py`.

3. **`loaded_from_fork=True` при ЛЮБОЙ загрузке из персистора** →
   `ParentPointer(app_id=None)` → pydantic ValidationError в
   `LocalTrackingClient.post_application_create` (при создании НОВОЙ
   tracker-директории).
   **Обход**: `_SafeLocalTrackingClient` в `application.py` — subclass,
   подменяет сломанный parent_pointer на None.

4. **Синтетическая запись state** (add_persona / create_session group) с
   `position="read_prompt"` ломает первый ход: resume ставит
   `PRIOR_STEP=read_prompt` → `get_next_node` ищет СЛЕДУЮЩЕЕ действие →
   первым переходом идёт `finish`.
   **Обход**: `position="stream_llm"` — существующий переход
   `stream_llm→read_prompt` приводит к entrypoint с корректными inputs.

5. **Burr inputs доходят только до ПЕРВОГО action** запуска. Всё, что
   должно быть в state (attachments, use_search, mode, continue_discussion,
   start_discussion), записывается в `read_prompt` через `writes`.

6. **`ApplicationBuilder` НЕ имеет `with_bind`**: DI делается через
   `burr.core.action.bind(action, **kwargs)` в `with_actions(...)`.

7. **`LocalTrackingClient.list_app_ids()` — заглушка** (возвращает []).
   Источник истины для списка сессий — SQLitePersister.

### Групповой чат

- **State сессии**: `mode` ("classic"|"group"), `personas` (list of dicts),
  `speaker_mode` ("dispatcher"|"round_robin"|"random"),
  `continue_discussion` / `start_discussion` (флаги одного хода),
  `history` (в group-режиме — поток сообщений с авторами
  `{"author", "name", "persona_id", "content", "ts", "attachments"}`).
- **История classic** — turn-based: `{"prompt", "response", "attachments",
  "search_context"}`. НЕ смешивать форматы.
- **Счётчик реплик** персоны убывает с каждой её репликой; генерация
  идёт, пока у хотя бы одного собеседника `counter > 0`. Диспетчер НЕ
  может завершить дискуссию досрочно (ответ «стоп» игнорируется).
  Safety-кап: `group_max_messages_per_turn` (40).
- **Язык чата** определяется по ПЕРВОМУ сообщению пользователя
  (`detect_chat_language`: кириллица→ru, румынские признаки→ro, иначе en)
  и фиксируется для всей дискуссии.
- **Поиск** в групповом чате выполняется ОДИН раз за ход (по сообщению
  пользователя), результаты даются всем персонам через `search_context`.

### SSE-события (web/app.py → app.js)

`token`, `reasoning`, `search`, `search_decision`, `search_error`,
`persona_start`, `persona_token`, `persona_done`, `error`, `done`
(в `done` также передаются `counters` — актуальные счётчики персон).

### Frontend

- Vanilla JS, без фреймворков. Cache-bust: при изменении `app.js` /
  `style.css` БАНДИТЬ версию в `index.html` (`?v=N`).
- Состояние: `currentSessionId`, `currentMode`, `currentPersonas`,
  `personaBarVisible` (localStorage).
- Все имена в DOM — через `textContent` (защита от XSS); markdown —
  через `window.MD.render` (экранирует вход).

## Окружение

- LLM-сервер: OpenAI-совместимый (`LLM_BASE_URL`, по умолчанию
  `http://192.168.0.155:9000/v1`). Модель поддерживает vision, video,
  file parts, `reasoning_effort` (none/low/medium/high).
- Веб-поиск: self-hosted SearXNG (`SEARXNG_URL`, format=json).
- БД сессий: `burr_sessions.sqlite` (SQLitePersister, таблица burr_state).
- Загрузки: `uploads/` (лимит 100 МБ на файл, 25 МБ на вложения хода).
- Переменные окружения — см. `config.py::from_env()` (все с дефолтами).

## Чек-лист перед коммитом

1. `python -m ruff check src app.py` — чисто.
2. `python -m ruff format src` — без изменений.
3. Сервер запускается: `python app.py` (порт 9988).
4. Классический чат работает (регресс).
5. Групповой чат: добавление персон, дискуссию, счётчики, язык.
6. Тестовые сессии удалены из БД после ручной проверки.

## Что НЕ делать

- Не мутировать `Settings` / `Persona` на месте (frozen) — только
  `dataclasses.replace`.
- Не запускать Burr-стрим из разных потоков (баг №1 выше).
- Не писать в state несериализуемые объекты (клиент LLM — только через bind).
- Не смешивать форматы history classic/group в одном коде.
- Не коммитить `*.sqlite`, `uploads/`, `.venv/`, `.ruff_cache/`.

## Навигация по кодовой базе

Для поиска по кодовой базе сначала используй Graphify CLI. Граф лежит в
`graphify-out/graph.json`, а сохранённый путь к Python-интерпретатору — в
`graphify-out/.graphify_python`.

Если `graphify.exe` в PATH падает с `Access denied`, запускай CLI через
сохранённый интерпретатор:

```powershell
& (Get-Content graphify-out/.graphify_python -Raw).Trim() -m graphify <команда>
```

Если `graphify-out/` существует, не перестраивай граф без необходимости:
сначала делай `query`, `explain`, `path` или `affected`.

### Основные команды навигации

- `graphify query "<запрос>"` — используй, когда нужно найти функциональность,
  поток данных или связанные компоненты по смыслу: «как работает SSE-стриминг»,
  «где создаются personas», «как устроен group chat».
- `graphify explain "<символ>"` — используй для конкретного символа, функции,
  класса или модуля: их расположение, назначение, соседи и связи в графе.
- `graphify path "<A>" "<B>"` — используй для трассировки shortest path между
  двумя сущностями: от SSE-роутера до Burr action, от config до web-сервера и т.п.
- `graphify affected "<символ>"` — используй для reverse traversal: какие узлы,
  модули или сущности могут пострадать от изменения выбранного символа.
- `graphify section "<запрос>"` — удобно для Markdown-документов и заголовков,
  когда нужно вынуть конкретную секцию из docs или проекта.
- `graphify god-nodes --top 10` — используй, когда нужно быстро увидеть
  архитектурные хабы и самые связанные узлы проекта.

### Точный поиск текстом

Для точных строк, сообщений ошибок, названий env-переменных, literal-значений и
быстрого grep-поиска используй `rg`, а не Graphify:

```powershell
rg -n "SEARXNG_URL" src
rg -n "continue_discussion" src
```

Эвристика: `rg` ищет точный текст; Graphify ищет связи и смысл в графе.

### Перестроение и обслуживание графа

- `graphify update .` — используй после изменений, если граф нужно обновить
  инкрементально без полного пересбора.
- `graphify cluster-only .` — используй, если нужно только пересчитать
  кластеры/лейблы по существующему графу.
- `graphify label .` — используй для переименования communities и обновления
  отчёта.
- `graphify diagnose multigraph --graph graphify-out/graph.json` — используй
  для диагностики схлопывания рёбер и проблем графа.

Команды Graphify выполняются из корня проекта.
Граф обычно обновляется автоматически внешним процессом, но после крупных
рефакторингов можно проверить актуальность и при необходимости обновить его.