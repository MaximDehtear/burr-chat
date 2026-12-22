# 03. State

Официальная документация: <https://burr.apache.org/docs/concepts/state/>

`State` — неизменяемый `Mapping`. **Любая операция возвращает новый объект.**

```python
state.update(foo=bar)          # НЕ меняет state — нужно использовать результат
```

Проверено:

```python
s = State({"a": 1})
s.update(a=99)
print(s["a"])      # 1 — оригинал не изменился
```

## Операции записи

| Операция | Что делает | StateDelta |
|---|---|---|
| `state.update(**kv)` | upsert | `SetFields` |
| `state.append(k=v)` | append в list (upsert) | `AppendFields` |
| `state.extend(k=[...])` | extend list (upsert) | `ExtendFields` |
| `state.increment(k=n)` | `+= n` | `IncrementFields` |
| `state.wipe(delete=[...])` | удалить ключи | `DeleteField` |
| `state.wipe(keep=[...])` | оставить только эти | `DeleteField` |

```python
s = State({"a": 1, "hist": [1]})
s.update(a=2, b=3)          # {'a': 2, 'b': 3}
s.append(hist=2)            # {'hist': [1, 2]}
s.extend(hist=[2, 3])       # {'hist': [1, 2, 3]}
s.increment(a=5)            # {'a': 6}
s.wipe(keep=["a"])          # {'a': 1}
s.wipe(delete=["hist"])     # {'a': 1}
```

Ошибки (проверено):

- `append` на не-list → `ValueError: Cannot append to non-appendable values`
- `increment` со строкой → `TypeError`
- `wipe(keep=..., delete=...)` одновременно → `ValueError`
- `wipe()` без аргументов → `TypeError` (нужно явно `keep=[]` или `delete=[...]`)

## Операции чтения

`Mapping`-интерфейс + extras:

```python
state["key"]              # KeyError, если ключа нет
state.get("key", default) # без исключения
state.keys()              # list ключей (включая __-служебные)
state.get_all()           # dict, копия
state.subset("a", "b")    # новый state только с этими ключами
state.subset("a", ignore_missing=False)  # KeyError при отсутствии
state.merge(other)        # values из other перекрывают
len(state), iter(state), dict(state)
```

Текст ошибки `KeyError` полезный:

```
Key "feedback" not found in state. Keys state knows about are: ['idea', 'script', 'approved'].
If you hit this within the context of an application, you want to
(a) ensure that an upstream action has produced this state/it is set as an initial state value and
(b) ensure that your action declares this as a read key.
```

## Служебные ключи

```python
app.state.get("__SEQUENCE_ID")
app.state.get("__PRIOR_STEP")
```

Модификация их вне фреймворка — undefined behavior.

## Сериализация

```python
state.serialize(**kwargs)          # -> dict
State.deserialize(json_dict)       # -> State
```

`serialize()` включает служебные ключи:

```python
{'a': 2, '__SEQUENCE_ID': 0, '__PRIOR_STEP': 'inc'}
```

Подробности — [08-serde.md](08-serde.md).

## Custom StateDelta

Базовый интерфейс:

```python
class StateDelta(abc.ABC):
    @classmethod
    def name(cls) -> str
    def reads(self) -> list[str]
    def writes(self) -> list[str]
    def validate(self, input_state: dict)
    def apply_mutate(self, inputs: dict)
    def serialize(self) -> dict
    def deserialize(cls, json_dict) -> StateDelta
```

`state.apply_operation(delta)` копирует только читаемые поля (deepcopy), вызывает `validate`, затем `apply_mutate`.

Встроенные: `SetFields`, `AppendFields`, `ExtendFields`, `IncrementFields`, `DeleteField` (модуль `burr.core.state`).

## Типизированный state

`state.data` — объект pydantic-модели, если задан `TypingSystem`. См. [09-typing.md](09-typing.md).
