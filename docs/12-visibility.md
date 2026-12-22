# 12. Additional Visibility (tracing)

Официальная документация: <https://burr.apache.org/docs/concepts/additional-visibility/>

Burr умеет видеть **внутри** действия: spans, зависимости между ними, произвольные наблюдения.

## Tracing внутри действия

Действие должно объявить input `__tracer` (`TracerFactory`):

```python
from burr.visibility import TracerFactory
from burr.core import action, State

@action(reads=["prompt"], writes=["response"])
def my_action(state: State, __tracer: TracerFactory) -> State:
    with __tracer("create_prompt"):
        modified_prompt = _modify_prompt(state["prompt"])
        with __tracer("check_prompt_safety"):
            if _is_unsafe(modified_prompt):
                modified_prompt = _fix(modified_prompt)
    with __tracer("call_llm", dependencies=["create_prompt"]):
        response = _query(prompt=modified_prompt)
    return state.update({"response": response})
```

Сигнатура вызова (проверена): `TracerFactory.__call__(span_name, span_dependencies=None) -> ActionSpanTracer`.

`dependencies` выражает DAG-структуру spans внутри действия (map на OpenTelemetry **span links**).

В классовом API: добавь `__tracer` в `inputs` и используй его внутри `run`.

## Observations

```python
__tracer.log_attributes(prompt_length=len(state["prompt"]), prompt=state["prompt"])

with __tracer("create_prompt") as t:
    t.log_attributes(modified_prompt=modified_prompt)
```

Методы: `log_attribute(key, value)`, `log_attributes(**attributes)`. Наблюдение — любой сериализуемый объект.

## `@trace()` на обычных функциях

```python
from burr.visibility import trace

@trace()
def _modify_prompt(prompt: str) -> str: ...

@action(reads=["prompt"], writes=["response"])
def my_action(state: State) -> State:
    modified = _modify_prompt(state["prompt"])
    return state.update({"response": _query(modified)})
```

Сигнатура: `trace(capture_inputs=True, capture_outputs=True, input_filterlist=None, span_name=None)`.

Создаёт span для функции + логирует параметры и возвращаемое значение. Можно отключить capture или отфильтровать параметры.

`ActionSpan` поля: `action`, `action_sequence_id`, `name`, `parent`, `sequence_id`, `child_count`.

## OpenTelemetry

### Захват OTel-событий

```python
pip install opentelemetry-instrumentation-openai
from opentelemetry.instrumentation.openai import OpenAIInstrumentor
OpenAIInstrumentor().instrument()

app = (
    ApplicationBuilder()
    .with_tracker("local", project="my_project", use_otel_tracing=True)
    .build()
)
```

Смешивает OTel-трассы с Burr-трассами в UI. Без `use_otel_tracing` — no-op.

### Экспорт в OTel

```python
from burr.integrations.opentelemetry import OpenTelemetryBridge
app = ApplicationBuilder().with_hooks(OpenTelemetryBridge(tracer=otel_tracer)).build()
```

Сигнатура: `OpenTelemetryBridge(tracer_name=None, tracer=None)`.

### `init_instruments()`

```python
from burr.integrations.opentelemetry import init_instruments
init_instruments("openai", "lancedb", "fastapi")
init_instruments(init_all=True)
```

Разрешённые имена (проверено,Literal-подсказки в IDE): `openai, anthropic, cohere, google_generativeai, mistral, ollama, transformers, together, bedrock, replicate, vertexai, groq, watsonx, alephalpha, pinecone, qdrant, chroma, milvus, weaviate, lancedb, marqo, redis, langchain, llama_index, haystack, requests, httpx, urllib, urllib3`.

## Ссылки

- <https://burr.apache.org/docs/concepts/additional-visibility/>
- <https://burr.apache.org/docs/reference/visibility/>
- Openllmetry: <https://github.com/traceloop/openllmetry>
- <https://opentelemetry-python-contrib.readthedocs.io/en/latest/>
