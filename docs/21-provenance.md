# 21. Прозрачность источников (что откуда и что подтверждено)

## Метод

Было три источника, с разным уровнем достоверности:

| Источник | Уровень | Что даёт |
|---|---|---|
| **Запуск кода** на `apache-burr==0.43.0` | самый высокий | фактическое поведение |
| **Чтение исходников** `.venv/Lib/site-packages/burr/**` | высокий | сигнатуры, структуры, проверки |
| **Веб** `burr.apache.org/docs/` | средний | структура, перечень фич, намерения авторов |

Веб использовался только для **структуры и перечня возможностей**. Всё, что написано как «проверено», получено из первых двух источников.

## Что реально прогонено

- `docs/verify.py` — **17 проверок**, все проходят (это исполняемый артефакт, а не описание).
- `examples/01..07` — 7 скриптов, каждый выполнен.
- ~25 ad-hoc прогонов по отдельным утверждениям.

Полный список проверок `verify.py`:

```
state ops
conditions
basic app + halt semantics
chat loop (inputs apply to first action only)
bind / optional inputs / tags
class-based action
streaming action
async app
persistence (in-memory + sqlite + fork)
pydantic typing
context + tracer
graph api + build-time validation
local tracker
parallelism MapStates
recursion / spawning parent
hooks
visualize
```

Дополнительно прогонено (вне `verify.py`):

| Утверждение | Результат |
|---|---|
| `is_async` — метод, не property | подтверждено падением `TypeError: 'bool' object is not callable` |
| `build(validate=True)` отсутствует | `TypeError` |
| `Graph.validate()` отсутствует | `hasattr == False` |
| `halt_before` не останавливает entrypoint | `ValueError` на missing inputs |
| `fn.with_name()` отсутствует на decorated function | `AttributeError` |
| `MapActionsAndStates.executor()` отсутствует | `hasattr == False` |
| `with_parallel_executor` принимает factory | factory работает, экземпляр принимается и падает при исполнении |
| `StreamingResultContainer.close()/aclose()` отсутствуют | `hasattr == False`, `contextlib.aclosing` падает |
| `LocalTrackingClient.list_app_ids()` — заглушка | возвращает `[]` |
| Трекинг требует определения действий в файле | `OSError: could not get source code` при `python -c` |
| `Input`/`lmda`/`bind`/`streaming_action`/`create_action` не в `burr.core` | `ImportError` |
| `map_reduce_action` — в `burr.core.parallelism` | подтверждено |
| `state.wipe()` без аргументов | `TypeError` |
| `Condition` без публичного `validate` | `AttributeError`; `Condition.KEY == "PROCEED"` |
| `app.builder` — property | подтверждено |
| `sequence_id` стартует с `None` | подтверждено |
| Persisted `state` — объект `State` со служебными ключами | подтверждено |
| `fork_from_sequence_id` = state ПОСЛЕ шага N | подтверждено |
| MCP отсутствует в 0.43.0 | файлов `*mcp*` в пакете нет |
| `graphviz` python-пакет есть, бинарник `dot` — нет | `ExecutableNotFound` |
| UI работает оффлайн | `/ready` и `/api/projects` → 200 |
| CLI `burr-test-case create` работает оффлайн | подтверждено выводом |
| Порядок hooks = порядок объявления | подтверждено |
| Sync-build + async-persister → ValueError | подтверждено |
| Async-build + sync-persister → ValueError | подтверждено |
| `mount_burr_ui` реально монтирует | подтверждено (`/burr` в routes) |
| `OpenTelemetryBridge` + `init_instruments` исполняются | подтверждено |
| `use_otel_tracing=True` не ломает трекер | подтверждено |
| `PassThroughMapActionsAndStates`, `map_reduce_action` исполняются | подтверждено |
| `SlowDownHook`, `StateAndResultsFullLogger` исполняются | подтверждено (2 строки jsonl) |
| `children.jsonl` создаётся при recursion | подтверждено |
| Hamilton helpers исполняются | подтверждено |
| `load_state` (deprecated) работает | подтверждено |
| Parallelism + typed state | **работает** — противоречит вебу, исправлено в 13-parallelism.md |
| `Requires-Python` | metadata: `>=3.9` (веб говорит 3.10+) — исправлено в 00-setup.md |
| Список extras | взят из metadata установленного пакета, а не из веба |
| pytest / IPython | отсутствуют в venv |

## Что осталось ТОЛЬКО из веба (не проверено)

Это надо читать как «заявлено авторами», а не как проверенный факт:

1. **S3 tracking** — модели деплоя (SQS event-driven, stream buffering, Terraform, конфигурация). Проверено только то, что модуль `burr/tracking/server/s3/backend.py` существует (`SQLiteS3Backend`). Поведение не проверялось — `boto3` не установлен.
2. **Planned capabilities** (`18-integrations.md`) — roadmap по определению не проверен: exception-based transitions, `commit`/`persist`/`hydrate`, checkpoint + GC state, Redis-backed state, evaluation SDK, LLM-as-judge.
3. **UI-фичи** — replay, сравнение прогонов, аннотации. Подтверждено только наличие `AnnotationsBackendMixin` и `create_annotation`/`update_annotation` в backend. Клиентское поведение UI не проверялось.
4. **`%burr_ui` magic** — не проверено: `IPython` не установлен.
5. **Интеграции, которые нельзя импортировать** — LangChain, Haystack, Instructor, Ray, Bedrock, Aerospike, PostgreSQL, Redis, MongoDB, aiosqlite, asyncpg. Подтверждено только наличие файлов в пакете и то, что импорт падает с `Missing plugin`. Поведение не проверялось.
6. **Сравнительная таблица с другими фреймворками и testimonials** — маркетинг из README, не технический факт.
7. **Burr Cloud** — только упоминание.

## Отдельно: веб-доки содержат примеры, которые НЕ работают на 0.43.0

Они собраны в [19-gotchas.md](19-gotchas.md) (22 пункта). Это не мои предположения — каждый пункт получен запуском.

## Как читать документацию

- Если в файле написано **«проверено»** — это результат запуска или чтения исходников установленного пакета.
- Если написано **«документация утверждает»** / **«по документации»** — это веб-источник, локально не подтверждённый.
- Если есть ⚠️ — веб расходится с фактическим поведением 0.43.0.

## Воспроизведение

```powershell
& c:\projects\burr\.venv\Scripts\Activate.ps1
python docs\verify.py          # 17 проверок
python examples\01_basic_app.py
...
python examples\07_tracker.py
```
