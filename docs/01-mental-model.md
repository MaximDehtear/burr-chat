# 01. Ментальная модель

Burr выражает приложение как **машину состояний** (граф/блок-схему) из обычных python-функций.

```mermaid
graph LR
    A[Action: читает state, пишет state] --> B[Transition: условие]
    B --> C[следующий Action]
```

Четыре сущности:

| Сущность | Что это | Модуль |
|---|---|---|
| `State` | неизменяемый словарь данных | `burr.core.state` |
| `Action` | узел: `run()` → результат, `update()` → новый state | `burr.core.action` |
| `Condition` | решение о переходе, основанное на state | `burr.core.action` |
| `Application` | граф + state + идентификаторы + хуки | `burr.core.application` |

Всё остальное (трекинг, память, observability) — это **hooks** (lifecycle-адаптеры).

## Action = Function + Reducer

```python
class Action(abc.ABC):
    @property
    def reads(self) -> list[str]: ...      # property
    def run(self, state, **run_kwargs) -> dict: ...   # метод
    @property
    def writes(self) -> list[str]: ...     # property
    def update(self, result: dict, state) -> State: ...  # метод
```

Функциональный API объединяет `run` + `update` в одну функцию (`SingleStepAction`).

## Как выполняется один шаг (проверено)

```python
current = state
read_state = current.subset(action.reads)      # subset по declared reads
result = action.run(read_state, **inputs)
new_state = action.update(result, current.subset(action.writes))
current = current.merge(new_state)
```

Псевдокод из документации; фактически `_step()` делает то же самое (`_run_function` → `_run_reducer`).

## Внутренние ключи state

Burr хранит служебные ключи, начинающиеся с `__`:

| Ключ | Значение |
|---|---|
| `__SEQUENCE_ID` | номер текущего шага |
| `__PRIOR_STEP` | имя последнего выполненного действия |

Их нельзя менять вручную — это undefined behavior. `state.keys()` их показывает; `burr.testing` и UI их вырезают.

## Минимальное приложение

```python
from burr.core import ApplicationBuilder, State, action

@action(reads=[], writes=["prompt", "chat_history"])
def human_input(state: State, prompt: str) -> State:
    return state.update(prompt=prompt).append(chat_history={"role": "user", "content": prompt})

@action(reads=["chat_history"], writes=["response", "chat_history"])
def ai_response(state: State) -> State:
    reply = f"you said: {state['chat_history'][-1]['content']}"
    return state.update(response=reply).append(chat_history={"role": "assistant", "content": reply})

app = (
    ApplicationBuilder()
    .with_actions(human_input, ai_response)
    .with_transitions(("human_input", "ai_response"), ("ai_response", "human_input"))
    .with_state(chat_history=[])
    .with_entrypoint("human_input")
    .build()
)
*_, state = app.run(halt_after=["ai_response"], inputs={"prompt": "Who was Aaron Burr, sir?"})
print(app.state["response"])
```

Burr **не** знает, как вызывать LLM. Он только управляет состоянием и порядком шагов.

## Что Burr не делает

- не проверяет, что объявленные `reads`/`writes` действительно выполняются (см. [19-gotchas.md](19-gotchas.md));
- не гарантирует, что граф достижим/валиден при `build()` (в 0.43.0 нет `build(validate=True)`);
- не обрабатывает исключения как условие перехода (в roadmap).
