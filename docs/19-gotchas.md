# 19. Gotchas — подтверждённые отличия от официальной документации

Всё ниже **проверено запуском** на `apache-burr==0.43.0`. Это не предположения.

## 1. `is_async` — метод, а не property

Официальный пример:

```python
class AsyncAction(Action):
    @property
    def is_async(self) -> bool:
        return True
```

Фактически падает:

```
TypeError: 'bool' object is not callable
```

Правильно:

```python
def is_async(self) -> bool:
    return True
```

Проверено: `isinstance(Action.is_async, property) == False`, `callable(...) == True`.

## 2. `build(validate=True)` не существует

Документация показывает `build(validate=True)` и `Graph.validate()`. В 0.43.0:

- `TypeError: ApplicationBuilder.build() got an unexpected keyword argument 'validate'`
- `hasattr(Graph, "validate") == False`

Что реально проверяется при build — см. [04-execution.md](04-execution.md). Ключ, который читается, но никогда не пишется, проявится только как `KeyError` в рантайме.

## 3. `halt_before` не работает на entrypoint

`run`/`iterate` всегда выполняют **минимум один шаг** перед проверкой halt-условий. Поэтому `halt_before=["X"]`, где `X` — entrypoint, не остановит: `X` выполнится и потребует свои inputs.

```python
app.run(halt_before=["review"])   # ValueError: Action review is missing required inputs: {'feedback'}
```

Это подтверждает и warning в документации («a single iteration will always be executed prior to testing for any halting conditions»), но пример `run(halt_before=["human_step"])` в разделе Human in the Loop работает только потому, что `human_step` достигается после `start`/`agent_work`.

## 4. `with_name()` нет на decorated function

Документация parallelism показывает `query_llm.with_name("query_llm")`. На decorated function это `AttributeError: 'function' object has no attribute 'with_name'`.

Правильно:

```python
from burr.core.action import create_action
named = create_action(query_llm, "query_llm")
```

`with_name()` есть только на экземплярах `Action`.

## 5. `MapActionsAndStates.executor()` не существует

Документация показывает:

```python
class TestMultiplePrompts(MapStates):
    def executor(self) -> Executor:
        return MultiThreadedExecutor(max_concurrency=10)
```

Проверено: `hasattr(MapActionsAndStates, "executor") == False`. Работает только `with_parallel_executor(...)` на builder.

## 6. `with_parallel_executor` принимает factory, не экземпляр

```python
.with_parallel_executor(lambda: ThreadPoolExecutor(max_workers=10))   # ✅
.with_parallel_executor(ThreadPoolExecutor())                        # принимается, падает при исполнении
```

Документация показывает второй вариант.

## 7. `close()` / `aclose()` на StreamingResultContainer отсутствуют

Документация streaming утверждает:

> `await async_streaming_result.aclose()` (or `streaming_result.close()`) does the same explicitly

Проверено: у `StreamingResultContainer` и `AsyncStreamingResultContainer` этих методов **нет**. `contextlib.aclosing(container)` падает с `AttributeError`.

Детерминированная очистка в 0.43.0:

```python
await container.streaming_result_generator.aclose()   # async
# sync: break достаточно, finally выполняется при выходе из цикла
```

## 8. `LocalTrackingClient.list_app_ids()` — заглушка

Возвращает `[]` всегда. Документация показывает его использование. Работает только `load(partition_key, app_id)`.

## 9. Трекинг не работает для действий, определённых не в файле

`graph.json` содержит `code` каждого действия через `inspect.getsource()`. При `python -c` или `exec`:

```
OSError: could not get source code
```

Определяй действия в `.py`-файлах.

## 10. `Input` и `lmda` не экспортируются из `burr.core`

```python
from burr.core import Input          # ImportError
from burr.core import lmda           # ImportError
```

Правильно:

```python
from burr.core.action import Input, lmda, Result, bind, streaming_action, create_action
```

Из `burr.core` экспортируется только: `Action, Application, ApplicationBuilder, ApplicationContext, ApplicationGraph, Condition, Graph, GraphBuilder, Result, State, action, default, expr, safe_expr, type_eraser, when`.

## 11. `burr.core.action` — имя модуля затёрто классом

`import burr.core.action` даёт модуль, но `burr.core.action` — это **класс-декоратор**. Поэтому `dir(burr.core.action)` показывает атрибуты декоратора (`pydantic`), а не содержимое модуля. Полный набор доступен через `sys.modules["burr.core.action"]` или прямой импорт имён.

## 12. `map_reduce_action` — в `burr.core.parallelism`, не в `burr.core.action`

```python
from burr.core.action import map_reduce_action   # ImportError
from burr.core.parallelism import map_reduce_action   # ✅
```

## 13. `state.wipe()` без аргументов падает

Документация подразумевает «wipe всё». Фактически `TypeError: argument of type 'NoneType' is not iterable`. Нужно `wipe(keep=[])` или `wipe(delete=[...])`.

## 14. `Condition` не имеет публичного `validate`

`when(...).validate(state)` → `AttributeError`. Внутренний метод — `_validate`. Публичный API: `run(state)` → `{Condition.KEY: bool}`, где `Condition.KEY == "PROCEED"`.

## 15. `app.builder` — property, не метод

Документация пишет `app.builder()`. Фактически это property: `app.builder` (вызов `app.builder()` → `TypeError: 'ApplicationBuilder' object is not callable`).

## 16. `sequence_id` стартует с `None`, а не с 0

До первого шага `app.sequence_id is None`. Первый шаг — `0`. Документация говорит «Note this is incremented prior to every step», что верно, но начальный вид отличается от ожидаемого.

## 17. Persisted `state` — объект `State`, не plain dict

`persisted["state"] == {"n": 2}` → `False`, потому что `State` содержит `__SEQUENCE_ID` и `__PRIOR_STEP`. Сравнивай `persisted["state"].get_all()`.

## 18. `fork_from_sequence_id` — состояние ПОСЛЕ шага

Ожидание «состояние перед шагом N» неверно. `fork_from_sequence_id=1` даёт state, сохранённый после шага 1.

## 19. `override_state_values` применяется после загрузки

Документация не описывает этот параметр. Проверено: если состояние найдено, `override_state_values` перекрывает загруженные значения; если не найдено — используется `default_state`.

## 20. MCP endpoint отсутствует в 0.43.0

Документация описывает MCP-инструменты. В установленном пакете файлов MCP нет — это функция более новой версии.

## 21. `burr.testing` требует pytest

`pytest_generate_tests` работает только при наличии pytest. В этом venv его нет.

## 22. `graphviz` python-пакет ≠ бинарник `dot`

`app.visualize()` возвращает `graphviz.Digraph` без вызова бинарника. Рендеринг в файл требует системного Graphviz.
