# 00. Установка и локальное окружение

## Текущее состояние этого проекта

```powershell
# venv уже создан
& c:\projects\burr\.venv\Scripts\Activate.ps1

python -c "import burr; print(burr.__file__)"
python -c "import importlib.metadata; print(importlib.metadata.version('apache-burr'))"   # 0.43.0
```

Burr требует **Python 3.10+** по официальной документации. Установленный пакет `0.43.0` в metadata declares `Requires-Python >=3.9` (3.9 dropped «as of the next release»). В этом venv — **Python 3.10.11**.
Ядро — **без зависимостей** (pure python). Всё остальное — опциональные extras.

```powershell
# фактические extras, объявленные в metadata УСТАНОВЛЕННОГО пакета 0.43.0
# (проверено: importlib.metadata.metadata('apache-burr').get_all('Provides-Extra'))
aiosqlite, asyncpg, bedrock, cli, developer, documentation, examples, graphviz,
hamilton, haystack, inappexamples, langfuse, learn, opentelemetry, postgresql,
psycopg2, pydantic, pymongo, ray, redis, release, start, streamlit, tests,
tracking, tracking-client, tracking-client-s3, tracking-server, tracking-server-s3
```

`[aerospike]` и `[mcp]` в этом списке **нет** — они есть только в описании на сайте (более новая версия).

## Что установлено оффлайн в этом venv

| Пакет | Статус |
|---|---|
| `apache-burr` 0.43.0 | ✅ |
| `graphviz` (python-обёртка) | ✅ — но **бинарник `dot` не установлен**, рендеринг PNG не работает |
| `pydantic` | ✅ |
| `openai` | ✅ |
| `opentelemetry-api/sdk/instrumentation` | ✅ |
| `streamlit` | ✅ |
| `apache-hamilton` | ✅ |
| `pandas` | ✅ |
| `fastapi`, `uvicorn`, `click`, `loguru`, `requests` | ✅ (нужны для UI/CLI) |
| `pytest` | ❌ — нужен для `burr.testing` |
| `IPython` | ❌ — нужен для `%burr_ui` magic |
| `redis`, `pymongo`, `asyncpg`, `psycopg2`, `aiosqlite`, `ray`, `boto3`, `langchain_core` | ❌ |

Проверить, что реально импортируется:

```powershell
python -c "import importlib
for m in ['burr.integrations.streamlit','burr.integrations.hamilton','burr.integrations.opentelemetry','burr.integrations.pydantic','burr.integrations.serde.pandas','burr.integrations.serde.pickle','burr.core.persistence']:
    importlib.import_module(m); print('OK', m)"
```

## Полный список extras

```powershell
pip install "apache-burr"                 # только ядро
pip install "apache-burr[start]"          # UI + CLI + демо (== [learn])
pip install "apache-burr[cli]"            # burr --help
pip install "apache-burr[graphviz]"       # visualize()
pip install "apache-burr[pydantic]"
pip install "apache-burr[postgresql]"     # psycopg2 / asyncpg
pip install "apache-burr[redis]"
pip install "apache-burr[aerospike]"
pip install "apache-burr[hamilton]"
pip install "apache-burr[haystack]"
pip install "apache-burr[streamlit]"
pip install "apache-burr[opentelemetry]"
pip install "apache-burr[bedrock]"        # boto3
pip install "apache-burr[tracking]"       # client + server
pip install "apache-burr[tracking-client]"
pip install "apache-burr[tracking-server]"
pip install "apache-burr[tracking-client-s3]"
pip install "apache-burr[tracking-server-s3]"
pip install "apache-burr[tests]"          # pytest
pip install "apache-burr[examples]"
pip install "apache-burr[developer]"
pip install "apache-burr[documentation]"
```

Комбинируются через запятую: `pip install "apache-burr[cli,tracking]"`.

Для poetry (там не работает `start`):

```powershell
poetry add loguru "apache-burr[tracking-client,tracking-server,streamlit,graphviz,hamilton]"
```

## Для graphviz-рендеринга нужен системный бинарник

Python-пакет `graphviz` только формирует DOT. `app.visualize(..., format="png")` вызывает `dot`:

```
graphviz.backend.execute.ExecutableNotFound: failed to execute WindowsPath('dot')
```

Что работает без бинарника:

```python
d = app.visualize()          # возвращает graphviz.Digraph
print(d.source)              # DOT-текст — этого достаточно
```

Установка бинарника (нужен интернет): `winget install Graphviz` или <https://graphviz.org/download/>.

## Минимальный рабочий цикл

```powershell
& c:\projects\burr\.venv\Scripts\Activate.ps1
python app.py                 # прогон + запись в ~/.burr/test
burr                        # UI на http://localhost:7241 (оффлайн, использует ~/.burr)
```

`burr` открывает браузер. Без открытия:

```powershell
burr run-server --no-open
```

Полезные флаги `burr run-server` (проверено):

```
--port 7241
--host 127.0.0.1              # 0.0.0.0 для контейнера
--no-open
--no-copy-demo_data           # именно так, с дефисом
--dev-mode
--backend local | s3
```

Переменные окружения сервера:

| Переменная | Значение по умолчанию |
|---|---|
| `burr_path` | `~/.burr` — где лежит проект |
| `BURR_BACKEND_IMPL` | `burr.tracking.server.backend.LocalBackend` |
| `BURR_SERVE_STATIC` | `true` |
| `PORT` | `8000` (для прямого запуска uvicorn) |

Прямой запуск сервера (без CLI):

```powershell
python -m uvicorn burr.tracking.server.run:app --port 7242 --host 127.0.0.1
```

Проверка оффлайн-работы:

```powershell
Invoke-WebRequest http://127.0.0.1:7242/ready          # 200
Invoke-WebRequest http://127.0.0.1:7242/api/projects   # 200
```

## Телеметрия

В 0.43.0 телеметрия **удалена** согласно политике ASF. `burr.telemetry.disable_telemetry()` — no-op с `DeprecationWarning`, `is_telemetry_enabled()` всегда `False`. Никаких сетевых вызовов из библиотеки нет.

## Консольные скрипты

```
burr                        -> run-server
burr-admin-server
burr-admin-build-ui         (нужен npm + git repo)
burr-admin-generate-demo-data
burr-admin-publish
burr-demo                   -> демо-чат-бот в UI
burr-test-case              -> генерация тест-кейсов
```
