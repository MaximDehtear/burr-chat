# 14. Recursive Applications

Официальная документация: <https://burr.apache.org/docs/concepts/recursion/>

Burr поддерживает sub-applications — Burr внутри Burr. Реализовано через tracking (связывание приложений); parallelism — syntactic sugar поверх этого.

## Паттерн

```python
from burr.core import action, State, ApplicationBuilder, ApplicationContext

@action(reads=["parameters_to_map"], writes=["joined_results"])
def run_multiple_sub_apps(state: State, __context: ApplicationContext) -> State:
    results = []
    for parameter_set in state["parameters_to_map"]:
        subapp = (
            ApplicationBuilder()
            .with_actions(...)
            .with_transitions(...)
            .with_tracker(__context.tracker.copy() if __context.tracker is not None else None)
            .with_spawning_parent(__context.app_id, __context.sequence_id, __context.partition_key)
            .with_entrypoint(...)
            .with_state(...)
            .build()
        )
        results.append(subapp.run(...))
    return state.update(joined_results=_join(results))
```

Проверенный минимальный вариант (`examples/06_parallelism.py`):

```python
@action(reads=["items"], writes=["done"])
def run_subapps(state: State, __context: ApplicationContext) -> State:
    @action(reads=["v"], writes=["v"])
    def leaf(state: State) -> State:
        return state

    results = []
    for value in state["items"]:
        sub = (
            ApplicationBuilder()
            .with_actions(leaf)
            .with_transitions(("leaf", "leaf"))
            .with_state(v=value)
            .with_entrypoint("leaf")
            .with_spawning_parent(__context.app_id, __context.sequence_id, __context.partition_key)
            .build()
        )
        sub.step()
        results.append(sub.state["v"])
    return state.update(done=results)
```

## Важно

1. `partition_key` можно не передавать, но `app_id` и `sequence_id` обязательны для трекинга.
2. Нужен `__context.tracker.copy()` — иначе можно повредить состояние трекинга.
3. Для persistence нужен **стабильный hash** app_id, чтобы sub-application могла загрузить своё состояние и продолжить.
4. Persisters через recursion пока не wire'ятся автоматически (кроме parallelism-пути) — управляй ими сам.

## Alternatives

Если нельзя wire'ить контекст (несколько слоёв абстракции):

```python
from burr.core import ApplicationContext

@action(reads=["x"], writes=["y"])
def my_action(state: State) -> State:
    context = ApplicationContext.get()
    ...
    .with_tracker(context.tracker.copy() if context.tracker is not None else None)
    .with_spawning_parent(context.app_id, context.sequence_id, context.partition_key)
```

`ApplicationContext` — context manager (`__enter__`/`__exit__`), `contextvars`-based, поэтому thread-safe и работает между вложенными вызовами.

## Inspection

```python
app.parent_pointer            # fork parent (или None)
app.spawning_parent_pointer   # spawn parent (или None)
```

`ParentPointer(app_id, partition_key, sequence_id)`.

Fork = «продолжить с того же места как новое приложение». Spawn = «это приложение целиком содержится внутри шага другого».

В UI дочерние приложения показываются как child.

## Future improvements (по документации)

1. first-class определение recursive application;
2. статическая визуализация рекурсии;
3. более эргономичная передача tracker'а.

## Ссылки

- <https://burr.apache.org/docs/concepts/recursion/>
- Пример: <https://github.com/apache/burr/tree/main/examples/recursive>
