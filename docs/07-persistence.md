# 07. State Persistence

Официальная документация: <https://burr.apache.org/docs/concepts/state-persistence/>

Позволяет сохранить состояние после каждого действия и продолжить с того же места после перезапуска.

## Ключи

| Ключ | Смысл |
|---|---|
| `app_id` | уникальный идентификатор прогона; если не задан — генерируется UUID |
| `partition_key` | группировка (например user id); может быть `None` |

```python
.with_identifiers(app_id=..., partition_key=..., sequence_id=...)
```

## Запись

```python
.with_state_persister(persister, on_every="step")   # только "step" поддерживается
```

Фреймворк оборачивает `BaseStateSaver` в `PersisterHook` (post-run).

⚠️ Персистент должен быть **инициализирован** до передачи в builder — иначе `RuntimeError: Uninitialized persister`.

```python
sp = SQLitePersister.from_values(db_path="burr_state.sqlite", table_name="burr_state")
sp.initialize()
```

## Чтение / инициализация

```python
.initialize_from(
    initializer,
    resume_at_next_action=True,
    default_state={},
    default_entrypoint="...",
    fork_from_app_id=None,
    fork_from_partition_key=None,
    fork_from_sequence_id=None,
    override_state_values=None,
)
```

- `initialize_from` **взаимоисключает** `with_state` и `with_entrypoint` (ValueError).
- Если состояния нет — используется `default_state`, `sequence_id` стартует с `None`. Loader не бросает ошибку при отсутствии данных.
- `resume_at_next_action=True` + `status == "completed"` → продолжается со следующего действия. `status == "failed"` → действие повторяется.
- `resume_at_next_action=False` → используется `default_entrypoint`.
- `fork_from_partition_key` / `fork_from_sequence_id` без `fork_from_app_id` → ValueError.
- Fork в тот же `app_id` → ValueError.
- `override_state_values` применяется **после** загрузки состояния (перекрывает загруженные значения).

Проверенный пример (`examples/03_persistence.py`):

```python
persister = SQLitePersister.from_values(db_path="burr_state.sqlite", table_name="burr_state")
persister.initialize()

def build(app_id, fork_from=None, fork_seq=None):
    return (
        ApplicationBuilder()
        .with_actions(bump)
        .with_transitions(("bump", "bump"))
        .initialize_from(
            persister,
            resume_at_next_action=True,
            default_state={"n": 0},
            default_entrypoint="bump",
            fork_from_app_id=fork_from,
            fork_from_partition_key="user-1" if fork_from else None,
            fork_from_sequence_id=fork_seq,
        )
        .with_state_persister(persister)
        .with_identifiers(app_id=app_id, partition_key="user-1")
    ).build()

app = build("app-1"); app.step(); app.step()
build("app-1").state["n"]          # 2 — восстановлено
forked = build("app-2", "app-1", 1)  # состояние ПОСЛЕ шага 1
```

Важно: `fork_from_sequence_id=N` — это состояние, сохранённое **после** шага N, а не перед ним.

## PersistedStateData

```python
{
  "partition_key": str,
  "app_id": str,
  "sequence_id": int,
  "position": str,          # имя действия
  "state": State,           # объект State (не dict)
  "created_at": str,
  "status": "completed" | "failed",
}
```

⚠️ `state` — это `State`, а не plain dict. Сравнение `persisted["state"] == {"n": 2}` работает только потому, что `State` реализует `Mapping` и содержит служебные ключи `__SEQUENCE_ID`/`__PRIOR_STEP`. Сравнивай через `.get_all()`.

## Бэкенды

Встроенные (без доп. зависимостей):

- `SQLitePersister` — sync, `from_config` / `from_values`, context-manager поддерживается, `.cleanup()`
- `InMemoryPersister` — для тестов
- `DevNullPersister`
- async-версии: `AsyncInMemoryPersister`, `AsyncDevNullPersister`, `AsyncBaseStatePersister`

Через `burr.integrations.persisters` (нужны extras):

| Модуль | Бэкенд |
|---|---|
| `b_psycopg2` | PostgreSQL (sync) |
| `b_asyncpg` | PostgreSQL (async) — для параллелизма нужен `use_pool=True` |
| `b_redis` | Redis |
| `b_pymongo` / `b_mongodb` | MongoDB |
| `b_aiosqlite` | SQLite async |
| `b_redis` | Redis |
| Aerospike | через extras |

Именование: `b_<db>-<library>`.

Инициализация:

```python
persister = PGPersister.from_values(host=..., port=..., user=..., password=..., database=..., use_pool=True)
```

Async-персистенты нельзя закрыть через `__del__` — используй context manager или `.cleanup()`.

Sync-приложение с async-персистентом → ValueError; и наоборот.

## Загрузка из трекера

`LocalTrackingClient` реализует loader, поэтому работает как persister+loader одновременно:

```python
tracker = LocalTrackingClient(project="my_project")
app = (
    ApplicationBuilder()
    .with_graph(base_graph)
    .initialize_from(
        tracker,
        resume_at_next_action=True,
        default_state={},
        default_entrypoint="...",
        fork_from_app_id=prior_app_id,
        fork_from_sequence_id=sequence_id,
        fork_from_partition_key=partition_key,
    )
    .with_tracker(tracker)
    .build()
)
```

⚠️ `LocalTrackingClient.list_app_ids()` — заглушка, возвращает `[]`. Работает только `load(partition_key, app_id)`.

## Custom persister

```python
class BaseStatePersister(BaseStateLoader, BaseStateSaver):
    def load(self, partition_key, app_id, sequence_id=None, **kwargs) -> Optional[PersistedStateData]
    def list_app_ids(self, partition_key, **kwargs) -> list[str]
    def initialize(self)
    def is_initialized(self) -> bool
    def save(self, partition_key, app_id, sequence_id, position, state, status, **kwargs)
    def is_async(self) -> bool
```

Порядок аргументов `save` проверен: `(partition_key, app_id, sequence_id, position, state, status)`.

## Ссылки

- <https://burr.apache.org/docs/concepts/state-persistence/>
- <https://burr.apache.org/docs/reference/persister/>
- Видео от Peanut Robotics: <https://www.youtube.com/watch?v=98vxhIcE6NI>
