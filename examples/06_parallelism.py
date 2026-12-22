"""Verified example 06: parallelism (MapStates / MapActions) + recursion.

Run: python examples/06_parallelism.py
"""
from concurrent.futures import ThreadPoolExecutor

from burr.core import ApplicationContext, ApplicationBuilder, Result, State, action
from burr.core.action import create_action
from burr.core.graph import GraphBuilder
from burr.core.parallelism import MapActions, MapStates, RunnableGraph


@action(reads=["prompt"], writes=["llm_output"])
def query_llm(state: State, model: str = "default") -> State:
    return state.update(llm_output=f"{model}:{state['prompt']}")


# --- MapStates: same action over different states ----------------------------
class TestPrompts(MapStates):
    def action(self, state, inputs):
        # a bare decorated function has no .with_name(); use create_action(fn, name)
        return create_action(query_llm, "query_llm")

    def states(self, state, context, inputs):
        for prompt in state["prompts"]:
            yield state.update(prompt=prompt)

    def reduce(self, state, states):
        return state.update(all_outputs=[s["llm_output"] for s in states])

    @property
    def reads(self):
        return ["prompts"]

    @property
    def writes(self):
        return ["all_outputs"]


# --- MapActions: different actions over the same state -----------------------
class TestModels(MapActions):
    def actions(self, state, context, inputs):
        for model in ["gpt-4", "o1"]:
            yield create_action(query_llm.bind(model=model), f"q_{model}")

    def state(self, state, inputs):
        return state.update(prompt="meaning of life")

    def reduce(self, state, states):
        return state.update(all_outputs=[s["llm_output"] for s in states])

    @property
    def reads(self):
        return ["prompt"]

    @property
    def writes(self):
        return ["all_outputs"]


app = (
    ApplicationBuilder()
    .with_parallel_executor(lambda: ThreadPoolExecutor(max_workers=2))  # factory, not instance
    .with_actions(prompts=TestPrompts(), out=Result("all_outputs"))
    .with_transitions(("prompts", "out"))
    .with_state(prompts=["p1", "p2"])
    .with_entrypoint("prompts")
    .build()
)
app.run(halt_after=["out"])
print("MapStates:", app.state["all_outputs"])

app2 = (
    ApplicationBuilder()
    .with_actions(models=TestModels(), out=Result("all_outputs"))
    .with_transitions(("models", "out"))
    .with_state(prompt="hi")
    .with_entrypoint("models")
    .build()
)
app2.run(halt_after=["out"])
print("MapActions:", app2.state["all_outputs"])

# --- subgraph as one action (RunnableGraph) ----------------------------------
@action(reads=["prompt"], writes=["processed"])
def process(state: State) -> State:
    return state.update(processed=state["prompt"])


graph = GraphBuilder().with_actions(process).build()
runnable = RunnableGraph(graph=graph, entrypoint="process", halt_after=["process"])
print("RunnableGraph:", runnable.entrypoint, runnable.halt_after)

# --- recursion: run a sub-application inside an action ------------------------
@action(reads=["items"], writes=["done"])
def run_subapps(state: State, __context: ApplicationContext) -> State:
    @action(reads=["v"], writes=["v"])
    def leaf(state: State) -> State:
        return state

    results = []
    for value in state["items"]:
        sub = (
            ApplicationBuilder()
            .with_actions(leaf)
            .with_transitions(("leaf", "leaf"))
            .with_state(v=value)
            .with_entrypoint("leaf")
            .with_spawning_parent(__context.app_id, __context.sequence_id, __context.partition_key)
            .build()
        )
        sub.step()
        results.append(sub.state["v"])
    return state.update(done=results)


app3 = (
    ApplicationBuilder()
    .with_actions(run_subapps, out=Result("done"))
    .with_transitions(("run_subapps", "out"))
    .with_state(items=[1, 2, 3])
    .with_entrypoint("run_subapps")
    .build()
)
app3.run(halt_after=["out"])
print("recursion:", app3.state["done"])
