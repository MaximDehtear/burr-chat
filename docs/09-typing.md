# 09. Typing State

Официальная документация: <https://burr.apache.org/docs/concepts/state-typing/>

Два уровня типизации через pydantic. Они могут работать вместе, если типы не конфликтуют.

## Application-level

```python
from pydantic import BaseModel
from burr.integrations.pydantic import PydanticTypingSystem
from burr.core import ApplicationBuilder

class ApplicationState(BaseModel):
    chat_history: list[dict[str, str]] = pydantic.Field(default_factory=list)
    prompt: str | None = None
    mode: str | None = None
    response: dict[str, str] | None = None

app = (
    ApplicationBuilder()
    .with_actions(...)
    .with_entrypoint(...)
    .with_typing(PydanticTypingSystem(ApplicationState))
    .with_state(ApplicationState())
    .build()
)

action_ran, result, state = app.run(inputs=...)
state.data          # объект ApplicationState
```

⚠️ Порядок важен: `with_typing()` должен быть вызван **до** `with_state(model_instance)`, иначе
`ValueError: You have not set a typing system, and you are passing in a typed state object.`

Интерфейс `TypingSystem` (`burr.core.typing`):

```python
construct_state(obj)
construct_data(state)
state_type()
state_pre_action_run_type(action_name)
state_post_action_run_type(action_name)
validate_state(state)
```

Есть `DictBasedTypingSystem` — дефолт, если typing не задан.

## Action-level

```python
from burr.core import action

@action.pydantic(reads=["prompt", "chat_history"], writes=["response"])
def image_response(state: ApplicationState, model: str = "dall-e-2") -> ApplicationState:
    state.response = {"content": response, "type": MODES[state.mode], "role": "assistant"}
    return state
```

Отличия:
- state и return type — pydantic-модель;
- мутация **in-place** допустима (для каждого запуска создаётся новый объект);
- обращение к ключу, не указанному в `reads`/`writes`, → ошибка;
- аккуратно с lists / указателями на списки.

Также есть `@streaming_action.pydantic(...)` и `pydantic_action` / `pydantic_streaming_action` в `burr.integrations.pydantic`.

## Когда использовать что

| | Application-level | Action-level |
|---|---|---|
| IDE-автодополнение на уровне приложения | ✅ | ❌ |
| Определяет схему целиком заранее | ✅ | ❌ |
| Более модульные действия | ❌ | ✅ |
| Inspection state до исполнения | ✅ | ✅ |

## Ограничения

Валидация реализована только на уровне action (по состоянию на 0.43.0). Параллелизм **не работает** с typed state.

## Ссылки

- <https://burr.apache.org/docs/concepts/state-typing/>
- Пример: <https://github.com/apache/burr/tree/main/examples/typed-state>
- `PydanticTypingSystem(model_type)` — единственный аргумент.
