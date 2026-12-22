"""Verified example 05: async application (abuild / arun / aiterate / astream_result).

Run: python examples/05_async_app.py
"""
import asyncio
from typing import AsyncGenerator

from burr.core import ApplicationBuilder, Result, State, action, default
from burr.core.action import streaming_action


@action(reads=["prompt"], writes=["response"])
async def llm_call(state: State) -> State:
    await asyncio.sleep(0)  # pretend I/O
    return state.update(response=f"echo: {state['prompt']}")


@streaming_action(reads=["prompt"], writes=["response"])
async def stream_call(state: State) -> AsyncGenerator:
    buf = []
    for token in ["a", "b"]:
        buf.append(token)
        yield {"token": token}, None
    yield {"response": "".join(buf)}, state.update(response="".join(buf))


async def main():
    app = await (
        ApplicationBuilder()
        .with_actions(llm_call, out=Result("response"))
        .with_transitions(("llm_call", "out"))
        .with_state(prompt="hello")
        .with_entrypoint("llm_call")
        .abuild()  # async builder
    )
    node, result, state = await app.arun(halt_after=["out"])
    print("arun:", node.name, result, state["response"])

    # async streaming
    app2 = await (
        ApplicationBuilder()
        .with_actions(stream_call)
        .with_transitions(("stream_call", "stream_call"))
        .with_state(prompt="hi")
        .with_entrypoint("stream_call")
        .abuild()
    )
    node, container = await app2.astream_result(halt_after=["stream_call"])
    async for item in container:
        print("  chunk:", item)
    print("final:", await container.get())

    # class-based async action: is_async is a METHOD in 0.43.0 (not a property)
    from burr.core.action import Action

    class AsyncCounter(Action):
        @property
        def reads(self):
            return ["n"]

        async def run(self, state: State, step: int) -> dict:
            await asyncio.sleep(0)
            return {"n": state["n"] + step}

        @property
        def writes(self):
            return ["n"]

        def update(self, result: dict, state: State) -> State:
            return state.update(**result)

        @property
        def inputs(self):
            return ["step"]

        def is_async(self) -> bool:  # METHOD, not property
            return True

    app3 = await (
        ApplicationBuilder()
        .with_actions(count=AsyncCounter())
        .with_transitions(("count", "count"))
        .with_state(n=0)
        .with_entrypoint("count")
        .abuild()
    )
    node, result, state = await app3.astep(inputs={"step": 3})
    print("astep:", node.name, result, state["n"])


asyncio.run(main())
