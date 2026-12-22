# 10. Streaming Actions

Официальная документация: <https://burr.apache.org/docs/concepts/streaming-actions/>

Действия могут отдавать промежуточные результаты через generator — ниже time-to-first-token.

## Правила

1. Промежуточные результаты отдаются через `yield`.
2. **Последний `yield` — финальный результат** (с собранным значением). Не забудь его.
3. Функция сама решает, как связать промежуточные и финальный результат.

## Функциональный API

```python
from typing import Generator
from burr.core.action import streaming_action

@streaming_action(reads=["prompt"], writes=["response"])
def streaming_chat_call(state: State, **run_kwargs) -> Generator:
    response = client.chat.completions.create(model="gpt-3.5-turbo",
        messages=[{"role": "user", "content": state["prompt"]}], stream=True)
    buffer = []
    for chunk in response:
        delta = chunk.choices[0].delta.content
        buffer.append(delta)
        yield {"response": delta}, None      # промежуточный: state update = None
    full = "".join(buffer)
    yield {"response": full}, state.append(response=full)   # финальный: есть state update
```

Формат: `yield (result, Optional[State])`.

Сигнатура декоратора: `streaming_action(reads, writes, tags=None)`.

## Классовый API

```python
from burr.core.action import StreamingAction

class StreamingChatCall(StreamingAction):
    def stream_run(self, state: State, **run_kwargs) -> Generator[dict, None, None]:
        buffer = []
        for chunk in response:
            buffer.append(delta)
            yield {"response": delta}
        yield {"response": "".join(buffer)}

    @property
    def reads(self): return ["prompt"]

    @property
    def writes(self): return ["response"]

    def update(self, result: dict, state: State) -> State:
        return state.append(response=result["response"])
```

Здесь `stream_run` yield-ит только result; логика split между `stream_run` и `update`.

Async-варианты: `AsyncStreamingAction`, `FunctionBasedStreamingAction`, `SingleStepStreamingAction`.

## Использование

```python
action, streaming_result = app.stream_result(halt_after="streaming_response", inputs={"prompt": prompt})
for result in streaming_result:
    print(result)                 # по одному

result, state = streaming_result.get()   # финальный результат + state
```

Async:

```python
action, async_stream = await app.astream_result(halt_after="streaming_response", inputs={"prompt": prompt})
async for result in async_stream:
    print(result)
result, state = await async_stream.get()
```

`stream_iterate` / `aistream_iterate` — generator пар `(action, container)`:

```python
for action, container in app.stream_iterate(halt_after=["out"]):
    print(action.name, list(container))
```

Проверенный вывод:

```
step: stream_response [{'token': 'Hello'}, {'token': ' '}, {'token': 'world'}]
step: out []
```

## `StreamingResultContainer`

Методы (проверено на 0.43.0): `get()`, `pass_through(results, final_state)`, атрибут `streaming_result_generator`.

⚠️ **`close()` / `aclose()` на контейнере отсутствуют** — это расхождение с официальной документацией. Детерминированная очистка:

- sync: `break` — cleanup (`finally`) выполняется при выходе из цикла;
- async: `break` + `await container.streaming_result_generator.aclose()` (`contextlib.aclosing` не работает, т.к. у контейнера нет `aclose()`).

## Остановка стрима досрочно

- Шаг, остановленный до завершения, **не обновляет state**.
- `post_run_step` получает исключение: `GeneratorExit` (закрыт) или `CancelledError` (задача отменена).
- Персистент фиксирует `status="failed"` → при resume действие повторится.

Проверено:

```python
node, cont = app.stream_result(halt_after=["s"])
for item in cont:
    break
print(app.state.get_all())     # {'q': 'x', '__SEQUENCE_ID': 0}  — state не обновился
# hook saw exception: GeneratorExit
```

Web-серверы: Starlette/FastAPI отменяют disconnected response через anyio cancel scope — cleanup может сам быть отменён; оборачивай обязательный cleanup в `anyio.CancelScope(shield=True)`. Не добавляй sync-хуки в async-приложение — они блокируют event loop.

## Considerations

- Все hooks/state update вызываются после исчерпания генератора (или исключения).
- `stream_result` на **не**-стриминговом действии работает: пустой iterator, результат через `.get()`.
- Если стриминговое действие — промежуточный узел графа, оно исполняется как обычное действие (полностью), результат возвращается одним элементом.
- Sync-стриминговое действие нельзя использовать как async — моста нет.

Смена поведения в 0.18.0 (для старых кодов): return type `Generator[Tuple[dict, Optional[State], None, None]]`, промежуточные `yield {...}, None`, финальный — `yield`, а не `return`.

## Ссылки

- <https://burr.apache.org/docs/concepts/streaming-actions/>
- Пример досрочной остановки: <https://github.com/apache/burr/tree/main/examples/streaming-early-stop>
- FastAPI SSE: <https://github.com/apache/burr/tree/main/examples/streaming-fastapi>
