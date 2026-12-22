# CONTRIBUTING.md — как вносить вклад в burr-chat

Спасибо за интерес к проекту! Это руководство объясняет, как настроить
окружение, запустить проверки и оформить вклад так, чтобы его было легко
принять.

## Содержание

1. [Кодекс поведения](#кодекс-поведения)
2. [С чего начать](#с-чего-начать)
3. [Настройка окружения](#настройка-окружения)
4. [Архитектура за 60 секунд](#архитектура-за-60-секунд)
5. [Процесс вкладa](#процесс-вклада)
6. [Стиль кода](#стиль-кода)
7. [Проверки перед PR](#проверки-перед-pr)
8. [Сообщения коммитов](#сообщения-коммитов)
9. [Где ask'ить вопросы](#где-ask'ить-вопросы)

## Кодекс поведения

Будьте добры и уважительны. Критикуйте код, а не людей. Мы ценим
разнообразие мнений и опыта.

## С чего начать

- Просмотрите [открытые issues](https://github.com/MaximDehtear/burr-chat/issues)
  с метками `good first issue` и `help wanted`.
- Прочитайте [AGENTS.md](AGENTS.md) — там описаны архитектура, конвенции
  и известные баги Apache Burr 0.43.0 с обходами. Это сэкономит вам часы.
- Если нашли баг — заведите issue с воспроизведением.

## Настройка окружения

```powershell
# 1. Клонировать
git clone https://github.com/MaximDehtear/burr-chat.git
cd burr-chat

# 2. Виртуальное окружение
python -m venv .venv
& .venv\Scripts\Activate.ps1        # Windows PowerShell
# source .venv/bin/activate          # Linux/macOS

# 3. Зависимости (editable-режим)
pip install -e .
pip install ruff                     # линтер (dev-зависимость)

# 4. Проверить, что всё работает
python -m ruff check src app.py
python app.py                        # веб-сервер на :9988
```

Нужен OpenAI-совместимый LLM-сервер (`LLM_BASE_URL`) и опционально
self-hosted SearXNG (`SEARXNG_URL`). Все переменные — с дефолтами,
см. [README.md](README.md#конфигурация).

## Архитектура за 60 секунд

```
src/burr_chat/
  config.py        Settings (frozen dataclass) — вся конфигурация из env
  llm.py           ChatClient Protocol + OpenAI-реализация, сборка сообщений
  personas.py      Карточки AI-собеседников, генератор имён/характеров
  application.py   Burr-граф: actions, transitions, фабрики приложений
  search.py        SearXNG-провайдер веб-поиска
  cli.py           CLI-режим
  web/             FastAPI: роутеры, SSE-стриминг, сессии, загрузки, статика
```

Ключевые документы:
- [AGENTS.md](AGENTS.md) — архитектура, конвенции, баги Burr и обходы.
- [docs/](docs/) — проверенная документация Apache Burr 0.43.0.
- [examples/](examples/) — исполняемые примеры Burr.

## Процесс вкладa

1. **Форк** репозитория и создание ветки от `main`:
   ```powershell
   git checkout -b feat/my-feature
   ```
2. **Изменения** с Follow'ом конвенций (см. ниже).
3. **Проверки** (см. [Проверки перед PR](#проверки-перед-pr)).
4. **Commit** с осмысленным сообщением (см. [Сообщения коммитов](#сообщения-коммитов)).
5. **Push** в свой форк и **Pull Request** в `main`.

## Стиль кода

- **Python 3.10+**, `from __future__ import annotations` везде.
- **Type hints** на всех публичных функциях и методах.
- **Ruff**: line-length 100, target py310, select `E,F,I,W,UP,B,SIM`.
  Конфиг — в [pyproject.toml](pyproject.toml).
- **Docstring-и на русском** в образовательном стиле: «зачем этот модуль»,
  «почему не иначе», объяснение концепций. Код должен учить.
- **Доменные исключения** (`ConfigError`, `LLMError`, `SearchError`, ...)
  с `raise ... from exc`.
- **Логгеры на модуль**: `logger = logging.getLogger(__name__)`.
- **DI через параметр**, не через globals.
- **Frozen dataclasses** для конфигурации (`Settings`, `Persona`);
  мутация через `dataclasses.replace`.

## Проверки перед PR

```powershell
# Линтинг и форматирование (ОБЯЗАТЕЛЬНО)
python -m ruff check src app.py
python -m ruff format src

# Документация Burr (если меняли docs/)
python docs/verify.py

# Ручная проверка веб-сервера
python app.py
# откройте http://127.0.0.1:9988 и проверьте:
#  - классический чат (регресс)
#  - групповой чат: добавление персон, дискуссию, счётчики, язык
```

CI (GitHub Actions) прогоняет `ruff check` + `ruff format --check` +
`docs/verify.py` на каждый push и PR —的红 flags будут видны сразу.

## Сообщения коммитов

Формат: `<type>: <краткое описание>` (императив, англ. или рус.):

- `feat: групповой чат с AI-собеседниками`
- `fix: дублирование промпта пользователя в build_group_messages`
- `docs: AGENTS.md — обход бага loaded_from_fork`
- `refactor: вынести SSE-стрим в streamTurn()`
- `chore: обновить .gitignore`

Тело коммита (опционально) — что и зачем изменено, если не очевидно из
заголовка.

## Где ask'ить вопросы

- [Issues](https://github.com/MaximDehtear/burr-chat/issues) — баги и
  предложения по проекту.
- [Discussions](https://github.com/MaximDehtear/burr-chat/discussions) —
  вопросы «как сделать», идеи, обсуждение архитектуры.

Спасибо, что помогаете проекту развиваться! 🐝
