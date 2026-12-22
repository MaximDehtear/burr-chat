# 05. Transitions и Conditions

Официальная документация: <https://burr.apache.org/docs/concepts/transitions/>

Переход — это `(from, to, condition)`. Без третьего элемента используется `default`.

```python
.with_transitions(
    ("from", "to", when(foo="bar")),
    ("from", "to", expr("epochs > 100")),
    ("from", "to", default),
    ("from", "to"),                 # == default
)
```

## Порядок проверки

- Условия проверяются **в порядке объявления**.
- Первое `True` выигрывает.
- Если ни одно не сработало — исполнение останавливается (`has_next_action() == False`), `run` возвращает `None`-кортеж с warning.
- `default` — catch-all: его нужно ставить **последним** для данного `from`. Дубликат default-перехода → `ValueError` при build.

## Условия

```python
from burr.core import when, expr, safe_expr, default
from burr.core.action import lmda, Condition
```

### `when(**kwargs)`

Базовое равенство:

```python
when(foo="bar")
when(foo="bar", baz="qux")     # AND
```

Операторы через `__` (полный список из `_OPERATORS`, проверено):

| Суффикс | Семантика |
|---|---|
| `key=value` | `==` (implicit) |
| `key__eq` | `==` |
| `key__ne` | `!=` |
| `key__lt` | `<` |
| `key__lte` | `<=` |
| `key__gt` | `>` |
| `key__gte` | `>=` |
| `key__in` | `value in collection` |
| `key__notin` | `value not in collection` |
| `key__contains` | `value in state[key]` |
| `key__is` | `is` |
| `key__isnot` | `is not` |

```python
when(age__gte=18)
when(score__gt=0, score__lte=100)
when(status__in=["active", "pending"])
when(tags__contains="python")
when(value__is=None)
```

Все ключи условия должны присутствовать в state, иначе `ValueError: Missing keys in state required by condition`.

### `expr(str)`

Полный `eval` над state. **Небезопасно для пользовательского ввода** (эквивалент произвольного выполнения кода). Только для строк, написанных разработчиком.

```python
expr("epochs > 100")
```

### `safe_expr(str)`

Опциональный безопасный вариант: парсит AST и интерпретирует напрямую, без `eval`. Разрешено:

- константы `int/float/str/bool/None`;
- имена, атрибуты (кроме dunder), subscript/slice;
- сравнения `== != < <= > >= in not in is is not`;
- `and`, `or`, `not`, унарные `+ -`;
- арифметика `+ - * / // % **`;
- литералы tuple/list/set/dict;
- вызовы **только** allowlisted builtins по голому имени: `len abs min max sum all any str int float bool`.

Запрещено: непрямые вызовы (`x.lower()`), keyword-аргументы, starred-аргументы, dunder-атрибуты, любые другие узлы.

```python
safe_expr("len(x) > 1")          # OK
safe_expr("x[0] == 1")           # OK
safe_expr("__import__('os')")    # ValueError
safe_expr("x.__class__")         # ValueError
safe_expr("x.lower()")           # ValueError
```

### `lmda(resolver, state_keys)`

```python
lmda(lambda st: st["age"] > 18, ["age"])
```

(Имя с опечаткой — `lmda` — это фактическое API. Не экспортируется из `burr.core`, только из `burr.core.action`.)

### `default`

`Condition.default` — всегда `True`, `name == "default"`.

## Комбинаторы

```python
~cond                 # инверсия
cond1 | cond2         # OR
cond1 & cond2         # AND
```

```python
with_transitions(
    ("from", "to", ~when(foo="baz")),
    ("from", "to", when(a=1) | when(b=2)),
    ("from", "to", when(a=1) & when(b=2)),   # == when(a=1, b=2)
)
```

## Результат условия

`Condition.run(state)` возвращает `{Condition.KEY: bool}`, где `Condition.KEY == "PROCEED"`.

```python
when(age=20).run(state)     # {'PROCEED': True}
```

Свойства `Condition`: `reads` (property), `name` (property), `resolver` (property). Методы: `run`, `validate` (приватный `_validate`).

## Graph API

```python
from burr.core import GraphBuilder

graph = (
    GraphBuilder()
    .with_actions(human_input, ai_response)
    .with_transitions(("human_input", "ai_response"), ("ai_response", "human_input"))
    .build()
)
app = ApplicationBuilder().with_graph(graph).with_state(chat_history=[]).with_entrypoint("human_input").build()
```

Зачем: переиспользование одного графа в web-сервере, сериализация графа, разделение логики графа и логики приложения.

Методы `Graph`: `get_next_node(prior_step, state, entrypoint)`, `get_action(name)`, `get_actions_by_tag(tag)`, `visualize(...)`. Поля: `actions`, `transitions`.

`with_graph` + `with_actions` с одинаковым именем → `ValueError` (дубликат).
