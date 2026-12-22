# 20. Cheat sheet

## Импорт

```python
from burr.core import (
    action, State, ApplicationBuilder, GraphBuilder,
    when, expr, safe_expr, default, Condition,
    Action, Application, ApplicationContext, ApplicationGraph, Result,
)
from burr.core.action import (          # эти НЕ экспортируются из burr.core
    Input, lmda, bind, streaming_action, create_action, type_eraser,
)
from burr.core.parallelism import MapStates, MapActions, MapActionsAndStates, RunnableGraph, SubGraphTask
from burr.core.persistence import SQLitePersister, InMemoryPersister, BaseStatePersister
from burr.lifecycle import PreRunStepHook, PostRunStepHook, PostApplicationCreateHook
from burr.visibility import TracerFactory, trace, ActionSpan
from burr.tracking.client import LocalTrackingClient
from burr.integrations.pydantic import PydanticTypingSystem
```

## Минимальное приложение

```python
@action(reads=["x"], writes=["y"])
def a(state: State) -> State:
    return state.update(y=state["x"] + 1)

app = (
    ApplicationBuilder()
    .with_actions(a)
    .with_transitions(("a", "a"))
    .with_state(x=0)
    .with_entrypoint("a")
    .build()
)
node, result, state = app.run(halt_after=["a"])
```

## Builder — полный набор

```python
ApplicationBuilder()
    .with_actions(*args, **kwargs)          # kwargs = имена узлов
    .with_transitions((from, to, condition), (from, to))
    .with_graph(graph) / .with_graphs(*graphs)
    .with_state(**initial)                  # или with_state(state_obj) при typing
    .with_entrypoint("name")
    .with_typing(PydanticTypingSystem(Model))
    .with_identifiers(app_id=None, partition_key=None, sequence_id=None)
    .with_hooks(*adapters)
    .with_tracker("local", project="default", params=None, use_otel_tracing=False)
    .with_state_persister(persister, on_every="step")
    .initialize_from(initializer, resume_at_next_action, default_state, default_entrypoint,
                     fork_from_app_id=None, fork_from_partition_key=None,
                     fork_from_sequence_id=None, override_state_values=None)
    .with_parallel_executor(factory)        # Callable[[], Executor]
    .with_spawning_parent(app_id, sequence_id, partition_key=None)
    .build() / await .abuild()
```

## State

```python
state.update(k=v)      state.append(k=v)     state.extend(k=[v])
state.increment(k=1)   state.wipe(keep=[...]) / state.wipe(delete=[...])
state.merge(other)     state.subset(*keys, ignore_missing=True)
state.get_all()        state.get(k, default)  state[k]  state.keys()
state.serialize()      State.deserialize(d)
```

## Conditions

```python
when(foo="bar")
when(age__gte=18)      # eq ne lt lte gt gte in notin contains is isnot
expr("epochs > 100")   # eval — небезопасно для пользовательского ввода
safe_expr("len(x) > 1")  # allowlisted AST
default                # всегда True
~cond, cond1 | cond2, cond1 & cond2
lmda(lambda st: st["age"] > 18, ["age"])
```

Порядок проверки = порядок объявления; первое True выигрывает; нет совпадений → остановка.

## Исполнение

```python
app.step(inputs={...})
app.iterate(halt_before=[...], halt_after=[...], inputs={...})
app.run(halt_before=[...], halt_after=[...], inputs={...})
app.stream_result(halt_after=[...], halt_before=None, inputs={...})
app.stream_iterate(halt_after=[...], halt_before=None, inputs={...})
# async: astep, aiterate, arun, astream_result, aistream_iterate
```

`halt_before` приоритетнее `halt_after`; минимум один шаг всегда выполняется; `inputs` — только для первого действия вызова. Теги: `"@tag:name"`.

## Инспекция

```python
app.state, app.graph, app.get_next_action(), app.has_next_action()
app.uid, app.partition_key, app.sequence_id, app.context
app.parent_pointer, app.spawning_parent_pointer, app.builder   # property
app.update_state(new_state), app.reset_to_entrypoint()
app.visualize(output_file_path=None, include_conditions=False, include_state=False,
              view=False, engine="graphviz", write_dot=False)
graph.get_action(name), graph.get_actions_by_tag(tag), graph.get_next_node(prior_step, state, entrypoint)
```

## Persistence

```python
p = SQLitePersister.from_values(db_path="...", table_name="burr_state")
p.initialize()                       # обязательно
p.save(partition_key, app_id, sequence_id, position, state, status)
p.load(partition_key, app_id, sequence_id=None)
p.list_app_ids(partition_key)
p.cleanup()
```

## Hooks

```python
class H(PreRunStepHook, PostRunStepHook):
    def pre_run_step(self, *, app_id, partition_key, sequence_id, state, action, inputs, **kw): ...
    def post_run_step(self, *, app_id, partition_key, sequence_id, state, action, result, exception, **kw): ...
```

## Tracing

```python
@action(reads=["x"], writes=["y"])
def a(state: State, __tracer: TracerFactory) -> State:
    with __tracer("span", dependencies=["other_span"]) as t:
        t.log_attributes(k=v)
    return state
```

## CLI

```powershell
burr                                   # UI на :7241
burr run-server --no-open --port 7242
burr-demo
burr-test-case create --project-name P --app-id A --sequence-id N --partition-key K --target-file-name t.json
```

## Ключевые ловушки (кратко)

1. `is_async` — метод, не property.
2. `build(validate=True)` нет.
3. `halt_before` не срабатывает на entrypoint.
4. `create_action(fn, name)` вместо `fn.with_name()`.
5. `with_parallel_executor` — factory.
6. У StreamingResultContainer нет `close()`/`aclose()`.
7. `LocalTrackingClient.list_app_ids()` возвращает `[]`.
8. Трекинг требует, чтобы действия были определены в файле (`inspect.getsource`).
9. `Input`, `lmda`, `bind`, `streaming_action`, `create_action` — только из `burr.core.action`.
10. `app.builder` — property.
11. `sequence_id` до первого шага — `None`.
12. Persisted `state` — объект `State` со служебными ключами.
13. `fork_from_sequence_id` — state после шага N.
14. Имя параметра действия должно быть `state`.
15. `state.wipe()` без аргументов падает.
