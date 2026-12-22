# 08. Serialization / Deserialization (serde)

Официальная документация: <https://burr.apache.org/docs/concepts/serde/>

Burr сериализует state в JSON. Всё, что не JSON-совместимо, needs custom serde.

## Как это работает

- `State.serialize(**kwargs)` → dict
- `State.deserialize(json_dict, **kwargs)` → State
- делегирует в `burr.core.serde.serialize` / `deserialize`
- персистенты и трекеры вызывают эти методы

Ключ-маркер: `serde.KEY == "__burr_serde__"`.

Базовые обработчики: `serialize_primitive`, `serialize_dict`, `serialize_list`.

## Type-based serde

```python
from burr.core import serde

class MyClass: ...

@serde.serialize.register(MyClass)
def serialize_myclass(value, myclass_kwargs: dict = None, **kwargs) -> dict:
    if myclass_kwargs is None:
        myclass_kwargs = {}
    return {
        serde.KEY: "myclass",          # обязательно — определяет десериализатор
        "value": some_custom_serialization(value, **myclass_kwargs),
    }

@serde.deserializer.register("myclass")
def deserialize_myclass(value: dict, myclass_kwargs: dict = None, **kwargs):
    if myclass_kwargs is None:
        myclass_kwargs = {}
    return some_custom_deserialization(value["value"], **myclass_kwargs)
```

Код должен быть импортирован/выполнен, чтобы регистрация произошла.

Проверенный пример:

```python
@serde.serialize.register(set)
def ser_set(value, **kwargs):
    return {serde.KEY: "set", "value": sorted(value)}

@serde.deserializer.register("set")
def deser_set(value, **kwargs):
    return set(value["value"])

s = State({"tags": {3, 1, 2}})
s.serialize()                       # {'tags': {'__burr_serde__': 'set', 'value': [1, 2, 3]}}
State.deserialize(s.serialize())    # {'tags': {1, 2, 3}}
```

## Field-level serde

Когда два поля одного типа нужно сериализовать по-разному:

```python
from burr.core import state

def my_field_serializer(value, **kwargs) -> dict:
    return {"value": _do_something(value)}

def my_field_deserializer(value: dict, **kwargs):
    return _do_something_back(value["value"])

state.register_field_serde("my_field", my_field_serializer, my_field_deserializer)
```

Проверено:

```python
state.register_field_serde("coords", lambda v, **kw: {"v": list(v)}, lambda v, **kw: tuple(v["v"]))
s = State({"coords": (1, 2)})
s.serialize()   # {'coords': {'v': [1, 2]}}
State.deserialize(s.serialize())["coords"]   # (1, 2)
```

Требования:
1. сериализатор возвращает dict;
2. обе сигнатуры должны иметь `**kwargs` (для кастомных аргументов). Называй kwargs через namespace, чтобы не конфликтовать.

Field-регистрация проверяется **до** type-based.

## Ограничения

Нельзя переопределить сериализацию всего `State` целиком — только отдельные поля.

## Готовые serde-плагины

| Плагин | Модуль | Требует |
|---|---|---|
| Pandas DataFrame | `burr.integrations.serde.pandas` | pandas ✅ установлен |
| LangChain объекты | `burr.integrations.serde.langchain` | langchain_core ❌ |
| Pickle (fallback) | `burr.integrations.serde.pickle` | ✅ |
| Pydantic | `burr.integrations.serde.pydantic` | pydantic ✅ |

Персистенты принимают `serde_kwargs` (например `SQLitePersister.from_values(..., serde_kwargs={...})`), трекер — `LocalTrackingClient(project=..., serde_kwargs=...)`.

## Ссылки

- <https://burr.apache.org/docs/concepts/serde/>
- <https://burr.apache.org/docs/reference/serde/>
- Видео walkthrough: <https://www.youtube.com/watch?v=Squ5IAeQBzc>
- Пример: <https://github.com/apache/burr/tree/main/examples/custom-serde>
