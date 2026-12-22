"""Verified example 04: streaming actions + hooks.

Run: python examples/04_streaming_and_hooks.py
"""
from typing import Generator

from burr.core import ApplicationBuilder, State, action, default
from burr.core.action import Result, streaming_action
from burr.lifecycle import PostRunStepHook, PreRunStepHook


class PrintHook(PreRunStepHook, PostRunStepHook):
    def pre_run_step(self, *, state, action, inputs, sequence_id, app_id, partition_key, **kw):
        print(f"[pre]  {action.name} seq={sequence_id} inputs={inputs}")

    def post_run_step(self, *, state, action, result, exception, sequence_id, app_id, partition_key, **kw):
        print(f"[post] {action.name} -> {result} (exc={exception})")


@streaming_action(reads=["prompt"], writes=["response"])
def stream_response(state: State) -> Generator:
    buffer = []
    for token in ["Hello", " ", "world"]:
        buffer.append(token)
        yield {"token": token}, None  # intermediate: no state update
    full = "".join(buffer)
    yield {"response": full}, state.update(response=full)  # final: the state update


@action(reads=["response"], writes=["shout"])
def shout(state: State) -> State:
    return state.update(shout=state["response"].upper())


app = (
    ApplicationBuilder()
    .with_actions(stream_response, shout, out=Result("shout"))
    .with_transitions(("stream_response", "shout"), ("shout", "out"))
    .with_state(prompt="hi")
    .with_entrypoint("stream_response")
    .with_hooks(PrintHook())
    .build()
)

node, container = app.stream_result(halt_after=["stream_response"])
print("streamed:", node.name)
for item in container:
    print("  chunk:", item)
result, state = container.get()
print("final:", result, "->", state["response"])

# Non-streaming actions work with stream_result too: empty iterator, result via .get()
node, container = app.stream_result(halt_after=["shout"])
print("non-streaming items:", list(container), "get():", container.get())

# stream_iterate: (action, container) per step
app2 = (
    ApplicationBuilder()
    .with_actions(stream_response, out=Result("response"))
    .with_transitions(("stream_response", "out"))
    .with_state(prompt="hi")
    .with_entrypoint("stream_response")
    .build()
)
for node, container in app2.stream_iterate(halt_after=["out"]):
    print("step:", node.name, list(container))
