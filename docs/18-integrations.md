# 18. Экосистема и интеграции

Официальная документация: <https://burr.apache.org/docs/ecosystem/>

Статус «✅» = импортируется в этом venv оффлайн. «❌» = нужен доп. пакет.

## LLM / AI frameworks

| Интеграция | Что даёт | Статус |
|---|---|---|
| OpenAI | обычные клиенты внутри действий | ✅ (`openai` установлен) |
| LangChain / LCEL | chains/runnables как действия + serde-плагин для объектов | ❌ (`langchain_core`) |
| Haystack | `HaystackAction`, pipeline → Burr graph | ❌ |
| Instructor | structured outputs | ❌ |

## Orchestration / dataflows

**Hamilton** ✅ — `burr.integrations.hamilton`:

```python
from burr.integrations.hamilton import Hamilton, from_state, from_value, update_state, append_state

helper = Hamilton(
    inputs={"prompt": from_state("prompt"), "model": from_value("gpt-4")},
    outputs={"response": update_state("response"), "history": append_state("history")},
    driver=driver,
)
```

Сигнатуры (проверены): `from_state(key, missing="drop"|"error")`, `from_value(value)`, `update_state(key)`, `append_state(key)`.

## Distributed computing

**Ray** ❌ — `burr.integrations.ray`, `RayExecutor` (подкласс `concurrent.futures.Executor`).

## State persistence

| Бэкенд | Статус |
|---|---|
| SQLite | ✅ встроен, sync + async |
| PostgreSQL (`b_psycopg2`, `b_asyncpg`) | ❌ |
| Redis (`b_redis`) | ❌ |
| MongoDB (`b_pymongo`, `b_mongodb`) | ❌ |
| Aerospike | ❌ — файла нет в 0.43.0; интеграция описана только на сайте (более новая версия) |

## Vector stores

LanceDB, Qdrant — через примеры (`examples/conversational-rag`).

## Observability

- OpenTelemetry ✅ — `OpenTelemetryBridge`, `BurrTrackingSpanProcessor`, `init_instruments`
- Traceloop / OpenLLMetry — через OTel instrumentation пакеты

## Data validation / serialization

- Pydantic ✅
- Pandas serde ✅
- Pickle serde ✅
- LangChain serde ❌

## Web & API

- FastAPI ✅ — SSE streaming, `mount_burr_ui`
- Streamlit ✅ — `render_state_machine(state)`, `render_explorer(app_state)`, `load_state_from_log_file(jsonl_log_file, app)`, `get_state`, `update_state`, `set_slider_to_current`, `render_action`, `render_state_results`
- Bedrock (`BedrockAction`, `BedrockStreamingAction`) ❌ — требует `boto3`
- Notebook magic `%burr_ui` ❌ — требует `IPython`

## Примеры из репозитория

| Категория | Примеры |
|---|---|
| Toy | counter, cowsay, choose-your-own-adventure |
| Chatbots | basic, GPT-like multimodal, conversational RAG + Hamilton |
| Agents | divide-and-conquer, agent patterns |
| Deployment | web-server, infrastructure, monitoring, AWS |
| Guardrails/tests | creating tests, pytest |
| Data science | ML training (hyperparameter tuning), simulation (time-series forecasting) |

<https://github.com/apache/burr/tree/main/examples>

## Planned capabilities (не реализовано)

- condition-переходы по исключениям (`error(APIException, max=3)`), retries;
- `commit` / `persist` / `hydrate`; checkpoint + GC state (linked-list diff вместо copy);
- компиляция/валидация графа на «невозможные» пути;
- evaluation/annotation SDK, LLM-as-judge;
- FastAPI-интеграция из коробки, hosted execution;
- Redis-backed state.

## Ссылки

- <https://burr.apache.org/docs/ecosystem/>
- <https://burr.apache.org/docs/concepts/planned-capabilities/>
- <https://burr.apache.org/docs/examples/>
