# 13. Parallelism

Официальная документация: <https://burr.apache.org/docs/concepts/parallelism/>

Burr исполняет несколько действий/подграфов параллельно по pattern map-reduce.

## Высокоуровневый API (`burr.core.parallelism`)

| Класс | Что делает |
|---|---|
| `MapStates` | один action/subgraph поверх разных состояний (разные промпты) |
| `MapActions` | разные actions поверх одного состояния (разные модели) |
| `MapActionsAndStates` | декартово произведение (базовый класс двух выше) |
| `PassThroughMapActionsAndStates` | passthrough-вариант |
| `RunnableGraph` | подграф как единое действие |

### MapStates

Методы (сигнатуры проверены):

```python
def action(self, state, inputs) -> Action | Callable | RunnableGraph
def states(self, state, context, inputs) -> Generator[State]
def reduce(self, state, results) -> State
@property reads / writes / inputs
```

Проверенный рабочий пример (`examples/06_parallelism.py`):

```python
from burr.core.action import create_action

@action(reads=["p"], writes=["r"])
def double(state: State) -> State:
    return state.update(r=state["p"] * 2)

class TestMultiplePrompts(MapStates):
    def action(self, state, inputs):
        # decorated function НЕ имеет .with_name() — используй create_action(fn, name)
        return create_action(double, "double")

    def states(self, state, context, inputs):
        for p in state["prompts"]:
            yield state.update(p=p)

    def reduce(self, state, states):
        return state.update(all_outputs=[s["llm_output"] for s in states])

    @property
    def reads(self): return ["prompts"]

    @property
    def writes(self): return ["all_outputs"]
```

⚠️ Официальный пример документации использует `query_llm.with_name("query_llm")` — на decorated function это **AttributeError**. Правильно: `create_action(fn, name)`.

### MapActions

```python
def actions(self, state, context, inputs) -> Generator[Action | Callable | RunnableGraph]
def state(self, state, inputs) -> State
def reduce(self, state, states) -> State
```

```python
class TestMultipleModels(MapActions):
    def actions(self, state, context, inputs):
        for model in ["gpt-4", "o1"]:
            yield create_action(query_llm.bind(model=model), f"q_{model}")

    def state(self, state, inputs):
        return state.update(prompt="meaning of life")

    def reduce(self, state, states):
        return state.update(all_outputs=[s["llm_output"] for s in states])

    @property
    def reads(self): return ["prompt"]
    @property
    def writes(self): return ["all_outputs"]
```

### MapActionsAndStates

Действует как декартово произведение `actions() × states()`.

## Executor

```python
app = ApplicationBuilder().with_parallel_executor(lambda: ThreadPoolExecutor(max_workers=10)).build()
```

⚠️ Параметр — **factory** (`Callable[[], Executor]`), а не экземпляр. Экземпляр принимается без ошибки на этапе builder, но падает при исполнении.

Дефолт — `ThreadPoolExecutor()`. В async-контексте executor не используется — `asyncio.gather`.

⚠️ Метод `executor()` на `MapActionsAndStates` **не существует** (проверено) — официальный пример с `def executor(self) -> Executor` не работает.

Два executor'а → ValueError.

## Низкоуровневый API

`TaskBasedParallelAction` — реализуй `tasks()` с генератором `SubGraphTask`:

```python
from burr.core.parallelism import SubGraphTask, TaskBasedParallelAction
import hashlib

class MultipleTaskExample(TaskBasedParallelAction):
    def tasks(self, state, context, inputs):
        for prompt in state["prompts"]:
            for action in [create_action(query_llm.bind(model="gpt-4"), "gpt_4_answer")]:
                yield SubGraphTask(
                    action=action,          # или RunnableGraph
                    state=state.update(prompt=prompt),
                    inputs={},
                    application_id=hashlib.sha256(context.app_id + action.name + prompt).hexdigest(),
                )

    def reduce(self, state, states):
        return state.update(all_llm_outputs=[s["llm_output"] for s in states])
```

Поля `SubGraphTask`: `graph`, `inputs`, `state`, `application_id`, `tracker`, `state_persister`, `state_initializer`.

## Cascade tracking/persistence

По умолчанию дочерние sub-applications наследуют от родителя:

1. tracker (`with_tracker`)
2. state persister (`with_state_persister`)
3. state loader (`initialize_from`)

Если объект реализует `.copy()`, вызывается он; иначе используется тот же экземпляр. Для не-многопоточных executor'ов tracker/persister должен быть сериализуемым, для многопоточных — thread-safe.

Переопределение на уровне класса:

```python
def tracker(self, **kwargs):        # "cascade" | None | объект
def state_persister(self, **kwargs) # "cascade" | None | объект
def state_initializer(self, **kwargs)
```

Проверено: эти три метода существуют; `executor()` — нет.

Application ID дочернего = стабильный hash `parent_app_id + child_key` (`key = f"{i}-{j}"`), поэтому порядок генераторов должен быть постоянным.

## Subgraphs

```python
from burr.core.graph import GraphBuilder
from burr.core.parallelism import RunnableGraph

graph = GraphBuilder().with_actions(process_prompt, query_llm).with_transitions(("process_prompt", "query_llm")).build()
runnable_graph = RunnableGraph(graph=graph, entrypoint="process_prompt", halt_after=["query_llm"])
```

`RunnableGraph.create(from_)` — оборачивает callable/action в одноузловой runnable graph.

## Async parallelism

1. `action`, `states`, `reduce` — async;
2. `is_async` → True;
3. async persisters с `use_pool=True`.

## Notes / ограничения

- Документация утверждает, что parallelism **не работает** с typed state. Проверено на 0.43.0: `MapStates` + `PydanticTypingSystem` **работает** (`app.step()` проходит без ошибки). Утверждение из доков не подтверждено — возможно, устарело.
- Экспериментальная фаза; API может меняться.
- Нет action-level executor'а.
- Нет graceful failure для sub-actions.

## Ссылки

- <https://burr.apache.org/docs/concepts/parallelism/>
- <https://burr.apache.org/docs/reference/parallelism/>
- Ray: `burr.integrations.ray` (`RayExecutor`) — требует `ray`
