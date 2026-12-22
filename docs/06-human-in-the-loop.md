# 06. Human in the Loop

Официальная документация: <https://burr.apache.org/docs/concepts/human-in-the-loop/>

Человек остаётся **вне** графа. Действие объявляет дополнительные параметры (runtime inputs); приложение останавливается перед этим действием, управление возвращается твоему коду, затем вызывается `run` снова с `inputs`.

```python
@action(reads=["draft"], writes=["approved"])
def human_step(state: State, approved: bool) -> State:
    return state.update(approved=approved)
```

## Базовый паттерн

```python
action, result, state = app.run(halt_before=["human_step"], inputs={"task": "write a note"})
# action.name == "human_step", result is None — действие ЕЩЁ не выполнено

action, result, state = app.run(halt_after=["finish"], inputs={"approved": True})
# первый шаг этого run — human_step, он получает inputs
```

Важно (проверено): `run` всегда выполняет **минимум один** шаг перед проверкой halt-условий. Поэтому `halt_before=["human_step"]` работает только если `human_step` достигнут после какого-то другого действия. Если `human_step` — entrypoint, он выполнится первым и потребует inputs.

Рабочий цикл:

```python
while True:
    prompt = input("you: ")
    if prompt == "exit":
        break
    action, result, state = app.run(halt_before=["human_input"], inputs={"prompt": prompt})
    print("ai:", state["response"])
```

Здесь первый шаг каждого `run` — `human_input` (получает `inputs`), затем граф идёт до `ai_response` и возвращается к `human_input`, где срабатывает halt.

## Несколько точек handoff

```python
inputs = {"email_to_respond": incoming, "response_instructions": instructions}
while True:
    action, result, state = app.run(
        halt_before=["clarify_instructions", "process_feedback"],
        halt_after=["final_result"],
        inputs=inputs,
    )
    if action.name == "clarify_instructions":
        answers = [input(q + " ") for q in state["clarification_questions"]]
        inputs = {"clarification_inputs": answers}
    elif action.name == "process_feedback":
        inputs = {"feedback": input("feedback (empty accepts the draft): ")}
    elif action.name == "final_result":
        break
```

Обязательно включай `halt_after=["final_result"]` — иначе граф уйдёт в тупик (undefined behavior).

## Теги

```python
@action(reads=["x"], writes=["y"], tags=["needs_human"])
def tagged(state: State, value: int) -> State: ...

app.run(halt_before=["@tag:needs_human"])
```

## `get_next_action()`

Позволяет узнать, какое действие следующее, **не** исполняя его — полезно для web-сервера (какую форму показать):

```python
app.get_next_action().name
```

## Web-серверы и persistence

Цикл не обязан жить в одном процессе. Каждый запрос: загрузить приложение, вызвать `run` один раз, вернуть. Следующий запрос даёт следующие `inputs`.

```python
app = (
    ApplicationBuilder()
    .with_graph(base_graph)
    .initialize_from(persister, resume_at_next_action=True, default_state={}, default_entrypoint="...")
    .with_state_persister(persister)
    .with_identifiers(app_id=app_id, partition_key=user_id)
    .build()
)
```

Человек может вернуться через секунды или дни. См. [07-persistence.md](07-persistence.md).

## Command-line only

Можно вызывать `input()` внутри действия и обойтись без внешнего цикла. Но это не работает для web-сервера, persisted-приложения или любого вызывающего, который не сидит на stdin. Предпочитай `halt_before` + `inputs`.

## Вложенные приложения

Halting внутри sub-application не виден `halt_before` родителя. Обёртка-действие запускает дочерний граф с `halt_before`, затем либо ставит флаг `need_input=True` и возвращается с переходом обратно на себя, либо копирует завершённое состояние дочернего приложения вверх.

## Примеры

- `examples/02_human_in_the_loop.py` — несколько handoff + tags.
- GitHub: `examples/email-assistant`, `examples/conversational-rag/graph_db_example/application.py`, `examples/web-server`.
