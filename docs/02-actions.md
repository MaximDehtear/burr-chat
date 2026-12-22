# 02. Actions

Официальная документация: <https://burr.apache.org/docs/concepts/actions/>

## Функциональный API

```python
from burr.core import action, State

@action(reads=["var_from_state"], writes=["var_to_update"], tags=["optional"])
def custom_action(state: State) -> State:
    return state.update(var_to_update=state["var_from_state"] + 1)
```

Сигнатура декоратора (проверено):

```python
action(reads: List[str], writes: List[str], tags: Optional[List[str]] = None)
```

Возвращает `FunctionRepresentingAction` — функцию с атрибутами `action_function` и `bind`.

Можно вернуть **только state** или **кортеж `(result, state)`**:

```python
@action(reads=["x"], writes=["y"])
def a(state: State) -> tuple[dict, State]:
    result = {"y": state["x"] + 1}
    return result, state.update(**result)
```

`result` — это то, что попадает в `post_run_step`, в UI и в тест-кейсы. Возврат только state эквивалентен пустому `result`.

⚠️ **Имя параметра должно быть `state`.** Любой другой параметр трактуется как input (см. ниже). Проверено: `def a(s: State)` → `ValueError: Action a is missing required inputs: {'s'}`.

## Inputs и bind

Параметры функции, не объявленные в `reads`/`writes`, — это **runtime inputs**.

```python
@action(reads=["x"], writes=["y"])
def my_action(state: State, client: Client, prompt: str) -> State:
    ...

# (1) привязать значения (эквивалент functools.partial)
app = ApplicationBuilder().with_actions(my_action=my_action.bind(client=client))

# (2) передать в рантайме
app.run(halt_after=["my_action"], inputs={"prompt": input()})
```

- `bind()` работает **только** с функциональным API. На классовом действии `action.bind(...)` → `AttributeError`.
- Параметр со значением по умолчанию = **optional input**.
- `inputs` применяется **только к первому действию** одного вызова `run`/`iterate`/`step`.
- Ключи, начинающиеся с `__`, в `inputs` запрещены (зарезервированы).
- Лишний ключ в `inputs` молча игнорируется (DEBUG-лог), но `validate_inputs()` на него ругается.

Проверенный пример:

```python
@action(reads=["x"], writes=["y"])
def add(state: State, by: int, note: str = "-") -> State:
    return state.update(y=state["x"] + by, note=note)

app = ApplicationBuilder().with_actions(add.bind(by=3)).with_transitions(("add", "add")).with_state(x=1).with_entrypoint("add").build()
app.step()
print(app.state["y"], app.state["note"])   # 4  -
```

## Инъекция контекста

`__context` — `ApplicationContext` с метаданными приложения:

```python
from burr.core import action, State, ApplicationContext

@action(reads=[...], writes=[...])
def my_action(state: State, __context: ApplicationContext) -> State:
    print(__context.app_id, __context.partition_key, __context.sequence_id, __context.action_name)
    return state
```

Поля `ApplicationContext` (проверено): `app_id`, `partition_key`, `sequence_id`, `tracker`, `parallel_executor_factory`, `state_initializer`, `state_persister`, `action_name`.

Также это context-manager: `ApplicationContext.get()` возвращает активный контекст (нужно, когда действие делегирует в другую библиотеку).

В классовом API `__context` нужно добавить и в `run`, и в `inputs`:

```python
class Counter(Action):
    def run(self, state: State, increment_by: int, __context: ApplicationContext) -> dict: ...
    @property
    def inputs(self): return ["increment_by", "__context"]
```

Аналогично `__tracer` (см. [12-visibility.md](12-visibility.md)).

## Классовый API

```python
from burr.core import Action, State

class CustomAction(Action):
    @property
    def reads(self) -> list[str]:
        return ["var_from_state"]

    def run(self, state: State, increment_by: int) -> dict:
        return {"var_to_update": state["var_from_state"] + increment_by}

    @property
    def writes(self) -> list[str]:
        return ["var_to_update"]

    def update(self, result: dict, state: State) -> State:
        return state.update(**result)

    @property
    def inputs(self) -> list[str]:
        return ["increment_by"]
```

⚠️ **`is_async` — это метод, а не property** (проверено на 0.43.0; официальная документация показывает `@property def is_async`, и этот пример **падает** с `TypeError: 'bool' object is not callable`):

```python
class AsyncAction(Action):
    def is_async(self) -> bool:          # метод, без @property
        return True

    async def run(self, state: State) -> dict: ...
```

`inputs` может возвращать:
- `list[str]` — только обязательные;
- `tuple[list[str], list[str]]` — (обязательные, опциональные).

```python
def inputs(self) -> tuple[list[str], list[str]]:
    return ["required"], ["optional"]
```

Действие без имени нельзя передать позиционно — нужен kwargs-синтаксис:

```python
app = ApplicationBuilder().with_actions(custom=CustomAction())
```

## Tagging

Теги — алиасы группы действий, работают в `halt_before`/`halt_after` как `@tag:<name>`:

```python
@action(reads=["x"], writes=["y"], tags=["response_to_display"])
def text_response(state: State) -> State: ...

app.run(halt_before=["@tag:response_to_display"])
app.graph.get_actions_by_tag("response_to_display")
```

## Специальные действия

```python
from burr.core import Result
from burr.core.action import Input, Placeholder
```

- `Result("key1", "key2")` — терминальное действие: `run()` возвращает выбранные поля state как результат, state не меняет.
- `Input("field")` — кладёт input прямо в state без обработки.
- `Placeholder(reads, writes)` — заглушка для построения графа; `run()` бросает `NotImplementedError`.

Проверено:

```python
app = ApplicationBuilder().with_actions(inp=Input("q"), out=Result("q")).with_transitions(("inp", "out")).with_state().with_entrypoint("inp").build()
node, res, state = app.run(halt_after=["out"], inputs={"q": "hello"})
print(res)   # {'q': 'hello'}
```

## Полезные свойства Action

```python
action.name            # property
action.reads           # property
action.writes          # property
action.inputs          # property
action.optional_and_required_inputs   # property -> (set, set)
action.validate_inputs(inputs)         # метод
action.is_async()      # метод
action.single_step     # property
action.streaming       # property
action.schema          # property
action.tags            # property
action.get_source()    # текст исходника (используется трекером)
action.with_name("x")  # копия с именем
action.with_params(**kw)  # для FunctionBasedAction
```

`create_action(fn, name)` — обёртка произвольной callable:

```python
from burr.core.action import create_action
named = create_action(my_func, "my_func")
```

`type_eraser` — декоратор для overrides `run`/`stream_run`/`run_and_update` с явными параметрами (убирает ошибку mypy `[override]`).

## Иерархия классов

```
Action(abc)
├── Function (reads, run, inputs, validate_inputs, is_async)
├── Reducer (writes, update)
├── SingleStepAction (run_and_update)
│   ├── FunctionBasedAction
│   └── SingleStepStreamingAction
│       └── FunctionBasedStreamingAction
├── StreamingAction (stream_run)
├── AsyncStreamingAction
├── Result
├── Input
├── Placeholder
└── TaskBasedParallelAction (tasks, reduce)
```
