# 11. Hooks (lifecycle adapters)

Официальная документация: <https://burr.apache.org/docs/concepts/hooks/>
Reference: <https://burr.apache.org/docs/reference/lifecycle/>

Hooks — единственный способ добавить observability, storage, задержки и т.п. Всё «production-поведение» Burr реализовано как hooks.

## Пример

```python
from burr.lifecycle import PostRunStepHook, PreRunStepHook
from burr.core import State, Action

class PrintLnHook(PostRunStepHook, PreRunStepHook):
    def pre_run_step(self, *, state: State, action: Action, **future_kwargs):
        print(f"Starting action: {action.name}")

    def post_run_step(self, *, state: State, action: Action, result, sequence_id, exception, **future_kwargs):
        print(f"Finishing action: {action.name}")

app = ApplicationBuilder().with_hooks(PrintLnHook()).build()
```

Проверенный вывод:

```
[pre]  stream_response seq=0 inputs={}
[post] stream_response -> {'response': 'Hello world'} (exc=None)
```

## Полный список hooks (`burr.lifecycle.base`)

| Hook | Сигнатура |
|---|---|
| `PreRunStepHook` | `pre_run_step(*, app_id, partition_key, sequence_id, state, action, inputs, **kw)` |
| `PostRunStepHook` | `post_run_step(*, app_id, partition_key, sequence_id, state, action, result, exception, **kw)` |
| `PostApplicationCreateHook` | `post_application_create(*, app_id, partition_key, state, application_graph, parent_pointer, spawning_parent_pointer, **kw)` |
| `PreApplicationExecuteCallHook` | `pre_run_execute_call(*, app_id, partition_key, state, method, **kw)` |
| `PostApplicationExecuteCallHook` | `post_run_execute_call(*, app_id, partition_key, state, method, exception, **kw)` |
| `PreStartSpanHook` | `pre_start_span(...)` |
| `PostEndSpanHook` | `post_end_span(...)` |
| `DoLogAttributeHook` | `do_log_attributes(...)` |
| `PreStartStreamHook` | `pre_start_stream(*, action, sequence_id, app_id, partition_key, **kw)` |
| `PostStreamItemHook` | `post_stream_item(*, item, item_index, stream_initialize_time, first_stream_item_start_time, action, sequence_id, app_id, partition_key, **kw)` |
| `PostEndStreamHook` | `post_end_stream(*, action, sequence_id, app_id, partition_key, **kw)` |

Для каждого есть async-версия (`PreRunStepHookAsync` и т.д.). Один класс может наследовать сколько угодно hooks, но не sync- и async-версию одного и того же.

⚠️ Sync-хуки вызываются и в sync-, и в async-методах. Async-хуки — только в async-методах.

## `ExecuteMethod` enum

`step, astep, iterate, aiterate, run, arun, stream_result, astream_result, stream_iterate, astream_iterate` — используется в `pre/post_run_execute_call`.

## Порядок вызова

Порядок hooks **не определён** — они вызываются в порядке объявления. Для pre-hooks планируется прямой порядок, для post — обратный, но это ещё не реализовано.

## Встроенные hooks (`burr.lifecycle.default`)

- `StateAndResultsFullLogger(jsonl_path, mode="append", json_dump=safe_json)`
- `SlowDownHook(pre_sleep_time=0.5, post_sleep_time=0.5)`

```python
from burr.lifecycle.default import SlowDownHook, StateAndResultsFullLogger
app = ApplicationBuilder().with_hooks(SlowDownHook(), StateAndResultsFullLogger("log.jsonl")).build()
```

## Internal

`LifecycleAdapterSet` (`burr.lifecycle.internal`): `adapters`, `call_all_lifecycle_hooks_sync`, `call_all_lifecycle_hooks_async`, `call_all_lifecycle_hooks_sync_and_async`, `with_new_adapters`.

## Что можно сделать через hooks

1. логировать каждый шаг в Datadog/OTel;
2. добавить задержку для рендеринга;
3. печатать на каждом шаге;
4. синхронизировать state во внешнюю БД (это и есть PersisterHook);
5. класть результаты в очередь для мониторинга.

## Ссылки

- <https://burr.apache.org/docs/concepts/hooks/>
- <https://burr.apache.org/docs/reference/lifecycle/#hooksref>
