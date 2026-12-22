# 15. Sync vs Async

Официальная документация: <https://burr.apache.org/docs/concepts/sync-vs-async/>

## TL;DR

| Ситуация | API |
|---|---|
| I/O-heavy, есть async API (FastAPI, async LLM clients) | `abuild()`, `arun()`, `aiterate()`, `astep()`, `astream_result()`, `aistream_iterate()` |
| CPU-bound (локальные модели) или нет async API | `build()`, `run()`, `iterate()`, `step()`, `stream_result()`, `stream_iterate()` |

## Checklist для async

1. async-реализации действий: `async def run`, и `is_async` → `True`;
2. `.abuild()` вместо `.build()`, `await` для всех I/O;
3. async hooks и async persisters;
4. для parallelism: async `actions`, `states`, `reduce`, `AsyncGenerator`, `is_async` → True;
5. async persisters с connection pool (`use_pool=True`) — прямые соединения нельзя шарить между задачами.

⚠️ `is_async` — **метод**, а не property (проверено на 0.43.0):

```python
class AsyncAction(Action):
    def is_async(self) -> bool:      # не @property
        return True

    async def run(self, state: State) -> dict: ...
```

Функциональные действия определяются автоматически: `inspect.iscoroutinefunction(self.run)`.

## Enforcement

Проверено:

- async-приложение (`abuild()`) + sync-метод (`step()`) → `ValueError: The application was build with .abuild() which needs to be executed in an asynchronous run.`
- sync-приложение (`build()`) + `arun()` → **разрешено** (не рекомендуется, блокирует event loop).

Таблица из документации (статусы):

| Комбинация | Статус |
|---|---|
| Sync hooks + sync builder + sync run | ✅ |
| Sync hooks + sync builder + async run | ⚠️ (будет deprecated) |
| Async hooks + sync builder + sync run | ⚠️ async hooks игнорируются |
| Async hooks + sync builder + async run | ⚠️ (лучше async builder) |
| Async hooks + async builder + async run | ✅ |
| Async hooks + async builder + sync run | ❌ |
| Sync hooks + async builder + sync run | ❌ |
| Sync hooks + async builder + async run | ⚠️ |

Sync-хуки в async-приложении блокируют event loop — не добавляй их «для простоты».

## Async cleanup

```python
async with AsyncPGPersister.from_values(..., use_pool=True) as persister:
    ...
# или
persister = await AsyncPGPersister.from_values(..., use_pool=True)
try:
    ...
finally:
    await persister.cleanup()
```

Sync-персистенты закрывают соединение при `__del__`; async — нет, поэтому `.cleanup()` обязателен.

## Параллелизм

Sync: 1:1 app → thread/process (кроме явного multithreading sub-actions через executor).
Async: несколько Burr-приложений параллельно на одном event loop — но приложение должно быть async на всю глубину, иначе блокирующий вызов остановит все.

## Ссылки

- <https://burr.apache.org/docs/concepts/sync-vs-async/>
- `burr.integrations.persisters.b_asyncpg` — `AsyncPGPersister`
