# 04. Execution: step / iterate / run / stream

Официальная документация: <https://burr.apache.org/docs/concepts/state-machine/>

## Четыре API исполнения

| API | Сигнатура (проверено) | Возвращает |
|---|---|---|
| `step` | `step(inputs=None)` | `(action, result, state)` или `None` на терминале |
| `iterate` | `iterate(*, halt_before=None, halt_after=None, inputs=None)` | generator; финальное значение — `StopIteration.value` |
| `run` | `run(*, halt_before=None, halt_after=None, inputs=None)` | `(action, result, state)` |
| `stream_result` | `stream_result(halt_after, halt_before=None, inputs=None)` | `(action, StreamingResultContainer)` |
| `stream_iterate` | `stream_iterate(halt_after=None, halt_before=None, inputs=None)` | generator `(action, container)` |

Async-зеркала: `astep`, `aiterate`, `arun`, `astream_result`, `aistream_iterate`.

## step

```python
action, result, state = app.step()
action, result, state = app.step(inputs={"prompt": input()})
```

На терминальном узле `step()` возвращает `None` (проверено) — нельзя распаковывать в кортеж.

## iterate

```python
for action, result, state in app.iterate(halt_after=["final_action"]):
    print(action.name, result)
```

В sync-контексте generator имеет возвращаемое значение:

```python
gen = app.iterate(halt_after=["bump"])
while True:
    try:
        node, result, state = next(gen)
    except StopIteration as e:
        final = e.value      # (action, result, state)
        break
```

В async-контексте `aiterate` ничего не возвращает (async generator не может).

Пустые `halt_after`/`halt_before` → риск бесконечного цикла (Burr логирует warning).

## run

`run` = обёртка над `iterate`, возвращает финальный кортеж.

```python
action, result, state = app.run(halt_after=["final_action_1", "final_action_2"])
```

## halt_before vs halt_after (критично)

Проверенное поведение `_should_halt_iterate`:

1. **Минимум один шаг всегда выполняется** до проверки условий останова.
2. `halt_before` проверяется **перед** выполнением узла → `result is None`, возвращается сам узел.
3. `halt_after` проверяется **после** выполнения → `result` = результат узла.
4. Если оба могут примениться, **`halt_before` приоритетнее**.
5. Останавливается на **первом** встреченном узле из списка.
6. `inputs` применяется **только к первому действию** вызова.

Следствие: `halt_before=["X"]` не сработает, если `X` — entrypoint. Burr выполнит `X` (и потребует его inputs), и только на следующем витке остановится.

```python
# НЕ работает: halt_before на entrypoint
app.run(halt_before=["review"])   # review выполнится, нужен inputs={'feedback': ...}
```

Правильная форма — halt перед узлом, который достигается **после** хотя бы одного шага:

```python
node, result, state = app.run(halt_before=["review"], inputs={"feedback": "make it sadder"})
# первый выполненный шаг — review (получает inputs),
# затем переход, и halt срабатывает, когда review снова стал следующим узлом
```

Если граф зашёл в тупик (нет переходов), `run` возвращает `(None, None, state)` с warning — это undefined behavior.

## Возврат `_return_value_iterate`

- сработал `halt_before` → `(get_next_action(), None, state)`
- сработал `halt_after` → `(prior_action, result, state)`

## Инспекция

```python
app.state                 # текущий State (изменения не сохраняются без update_state)
app.update_state(new_state)
app.get_next_action()     # Optional[Action]
app.has_next_action()     # bool
app.graph                 # ApplicationGraph
app.uid                   # app_id
app.partition_key
app.sequence_id           # см. ниже
app.context               # ApplicationContext
app.parent_pointer        # fork parent или None
app.spawning_parent_pointer
app.builder               # builder, который создал приложение (property, не метод)
app.visualize(output_file_path=None, include_conditions=False, include_state=False,
              view=False, engine="graphviz", write_dot=False, **engine_kwargs)
```

`sequence_id` (проверено):

- до первого шага — `None`;
- `step()` **инкрементит** sequence перед выполнением, поэтому хуки видят номер текущего шага;
- после первого шага — `0`, после второго — `1`, и т.д.

```python
print(app.sequence_id)   # None
app.step()
print(app.sequence_id)   # 0
```

## Валидация графа при build

В 0.43.0 `build(validate=True)` **не существует** (`TypeError`). `Graph.validate()` тоже отсутствует.

Что проверяется при `build()`:

- `with_actions` вызван и непустой;
- имена действий уникальны;
- все `from`/`to` переходов есть в actions;
- дубликат default-перехода для одного `from` → `ValueError: ... is redundant`;
- entrypoint задан и присутствует в actions;
- `app_id` не `None` при build. Но `with_identifiers(app_id=None)` его не обнуляет — остаётся автогенерированный UUID; ошибка возникает, только если `app_id` стал `None` явно.

Ключ, который читается, но никогда не пишется, проявится только как `KeyError` в рантайме.

## Visualize без бинарника graphviz

```python
d = app.visualize()      # graphviz.Digraph
print(d.source)          # DOT-текст — работает без `dot`
```

Рендеринг в файл требует системного бинарника `dot`.
