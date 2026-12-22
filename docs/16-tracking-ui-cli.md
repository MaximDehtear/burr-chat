# 16. Tracking, UI и CLI

Официальная документация: <https://burr.apache.org/docs/concepts/tracking/> и <https://burr.apache.org/docs/ui/>

## Модель данных

1. **Projects** — верхний уровень (`project` в `with_tracker`).
2. **Applications** — прогоны внутри проекта (аналог trace), `app_id`.
3. **Steps** — каждое исполненное действие: state, inputs, results, timestamps.

## with_tracker

```python
app = (
    ApplicationBuilder()
    .with_tracker("local", project="my-project", params={}, use_otel_tracing=False)
    .build()
)
```

Сигнатура (проверена):

```python
with_tracker(tracker: "local" | TrackingClient, project: str = "default",
             params: dict = None, use_otel_tracing: bool = False)
```

Что делает tracker:

1. логирует статическое представление state machine;
2. логирует до/после каждого шага: имя, inputs, state на момент исполнения, timestamps.

Сейчас поддерживается только `LocalTrackingClient` (пишет на файловую систему), по умолчанию в `~/.burr`.

```python
from burr.tracking.client import LocalTrackingClient
tracker = LocalTrackingClient(project="my-project", storage_dir="~/.burr", serde_kwargs=None)
```

Методы: `copy()`, `get_storage_path(project, storage_dir)`, `app_log_exists(project, app_id, storage_dir)`, `load_state(project, app_id, sequence_id=-1, storage_dir=...)` (deprecated — используй `initialize_from`), `list_app_ids` (⚠️ заглушка, возвращает `[]`), `load(partition_key, app_id, sequence_id=None)`.

## Структура файлов (проверено)

```
~/.burr/<project>/<app_id>/
    log.jsonl        # begin_entry / end_entry на каждый шаг
    graph.json       # статическое представление графа (включая исходник каждого действия)
    metadata.json    # partition_key, parent_pointer, spawning_parent_pointer
    children.jsonl   # дочерние приложения (recursion)
```

Пример записи `log.jsonl`:

```json
{"type": "begin_entry", "action": "a", "state": null}
{"type": "end_entry", "action": "a", "state": {"x": 1, "__SEQUENCE_ID": 0, "y": 1, "__PRIOR_STEP": "a"}}
```

⚠️ `graph.json` содержит `code` для каждого действия — `inspect.getsource()`. Поэтому **трекинг не работает для действий, определённых через `python -c` или exec** (`OSError: could not get source code`). Определяй действия в файлах.

## UI

```powershell
burr                       # порт 7241, открывает браузер
burr run-server --no-open  # без открытия браузера
burr-demo                  # демо-чат-бот
```

Флаги `run-server` (проверены): `--port`, `--host`, `--no-open`, `--no-copy-demo_data`, `--dev-mode`, `--backend local|s3`.

Env: `burr_path` (переопределяет `~/.burr` **только для CLI-server**, `_run_server` читает его; `LocalTrackingClient` этот env не читает — у него свой `storage_dir`), `BURR_BACKEND_IMPL`, `BURR_SERVE_STATIC`, `PORT`.

UI работает полностью оффлайн — prebuilt assets (`burr/tracking/server/build/`) идут в поставке. Проверено:

```powershell
Invoke-WebRequest http://127.0.0.1:7242/ready          # 200
Invoke-WebRequest http://127.0.0.1:7242/api/projects   # 200
```

### Notebook / Colab

```python
%load_ext burr.integrations.notebook
%burr_ui
%burr_ui --no-iframe
```

Требует `IPython` (в этом venv не установлен).

### Mount в существующий FastAPI

```python
from fastapi import FastAPI
from burr.tracking.server.run import mount_burr_ui

app = FastAPI()
mount_burr_ui(app, path="/burr", name="burr-ui", serve_static=True)
```

### MCP endpoint

⚠️ В 0.43.0 **отсутствует** (файлов `*mcp*` в пакете нет). Это функция более новой версии. Документация описывает:

```powershell
pip install "apache-burr[mcp]"
BURR_MCP_ENABLED=true burr
claude mcp add --transport http burr http://localhost:7241/mcp
```

Инструменты: `list_projects`, `list_apps`, `get_app`, `get_step`, `diff_state`, `key_history`, `export_test_case`, `annotate_step`, `list_annotations`. Env: `BURR_MCP_ENABLED`, `BURR_MCP_GROUPS`, `BURR_MCP_MAX_CHARS`.

## S3 tracking

`burr.tracking.s3client` (требует `tracking-client-s3`), backend `SQLiteS3Backend`. Модели деплоя: SQS event-driven, stream buffering. Документация: <https://burr.apache.org/docs/concepts/s3-tracking-aws/>.

## CLI

```powershell
burr-test-case create --project-name NAME --partition-key KEY --app-id ID --sequence-id N \
  --target-file-name /tmp/test-case.json --serde-module module --action-name name
```

Проверено — работает оффлайн с данными в `~/.burr`:

```json
{
  "action": "out",
  "name": "out_a1_1",
  "input_state": {"x": 1, "y": 1},
  "expected_state": {"x": 1, "y": 1}
}
```

Печатает готовый pytest-тест для copy/paste. Для sequence_id=0 input_state отсутствует (предыдущего шага нет) — это нормально, заполни вручную.

Другие команды: `burr-admin-server`, `burr-admin-build-ui` (нужен npm), `burr-admin-generate-demo-data`, `burr-demo`.

## Ссылки

- <https://burr.apache.org/docs/concepts/tracking/>
- <https://burr.apache.org/docs/ui/getting-started/>
- <https://burr.apache.org/docs/ui/notebook/>
- <https://burr.apache.org/docs/ui/deployment/>
- <https://burr.apache.org/docs/reference/tracking/>
