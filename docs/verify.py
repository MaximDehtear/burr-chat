"""Offline verification of every Burr API pattern that appears in docs/.

Nothing here hits the network. Run: python docs/verify.py
All 17 checks pass on apache-burr 0.43.0.
"""
import asyncio
import os
import sys
import tempfile
import uuid
from typing import Generator, Optional

from burr.core import (
    Action,
    ApplicationContext,
    ApplicationBuilder,
    Condition,
    GraphBuilder,
    State,
    action,
    default,
    expr,
    safe_expr,
    when,
)
from burr.core.action import Input, Result, bind, streaming_action
from burr.core.persistence import InMemoryPersister, SQLitePersister
from burr.core.typing import TypingSystem
from burr.integrations.pydantic import PydanticTypingSystem
from burr.visibility import TracerFactory
from pydantic import BaseModel

FAILS = []


def check(name, fn):
    try:
        fn()
        print(f"OK   {name}")
    except Exception as e:  # noqa: BLE001
        FAILS.append((name, repr(e)))
        print(f"FAIL {name}: {e!r}")


# ---------------------------------------------------------------- 1. state ops
def state_ops():
    s = State({"a": 1, "hist": [1]})
    assert s.update(a=2)["a"] == 2
    assert s.append(hist=2)["hist"] == [1, 2]
    assert s.extend(hist=[2, 3])["hist"] == [1, 2, 3]
    assert s.increment(a=5)["a"] == 6
    assert s.wipe(keep=["a"]).keys() == ["a"]
    assert s.wipe(delete=["hist"]).keys() == ["a"]
    assert s.subset("a").keys() == ["a"]
    assert s.merge(State({"b": 3}))["b"] == 3
    assert s.get_all()["a"] == 1
    assert s.serialize()["a"] == 1
    assert State.deserialize(s.serialize())["a"] == 1
    assert s.get("nope", "default") == "default"
    assert s["a"] == 1  # __getitem__
    # immutability: original untouched
    s.update(a=99)
    assert s["a"] == 1


check("state ops", state_ops)


# ---------------------------------------------------------------- 2. conditions
def conditions():
    s = State({"age": 20, "status": "active", "tags": ["py"], "value": None})
    K = Condition.KEY
    assert K == "PROCEED"
    assert when(age=20).run(s)[K] is True
    assert when(age__gte=18).run(s)[K] is True
    assert when(age__lt=18).run(s)[K] is False
    assert when(status__in=["active", "x"]).run(s)[K] is True
    assert when(status__notin=["banned"]).run(s)[K] is True
    assert when(tags__contains="py").run(s)[K] is True
    assert when(value__is=None).run(s)[K] is True
    assert when(value__isnot=None).run(s)[K] is False
    assert when(age__ne=19).run(s)[K] is True
    assert (~when(age=19)).run(s)[K] is True
    assert (when(age=20) | when(age=19)).run(s)[K] is True
    assert (when(age=20) & when(status="active")).run(s)[K] is True
    assert expr("age > 18").run(s)[K] is True
    assert safe_expr("age > 18").run(s)[K] is True
    assert default.run(s)[K] is True
    assert Condition.lmda(lambda st: st["age"] > 18, ["age"]).run(s)[K] is True
    # missing key -> ValueError from Condition._validate
    try:
        when(missing=1).run(State({}))
        raise AssertionError("should have raised")
    except ValueError:
        pass
    # safe_expr rejects attribute access
    try:
        safe_expr("__import__('os').system('x')").run(s)
        raise AssertionError("safe_expr should have rejected")
    except Exception:
        pass


check("conditions", conditions)


# ---------------------------------------------------------------- 3. basic app + halt semantics
def basic_app():
    @action(reads=["idea"], writes=["script"])
    def gen(state: State) -> State:
        return state.update(script=f"about {state['idea']}")

    @action(reads=[], writes=["approved"])
    def review(state: State, feedback: str) -> State:
        return state.update(approved=feedback == "ok")

    @action(reads=["script"], writes=["script"])
    def revise(state: State) -> State:
        return state.update(script=state["script"] + " +rev")

    app = (
        ApplicationBuilder()
        .with_actions(gen, review, revise, terminal=Result("script"))
        .with_transitions(
            ("gen", "review"),
            ("review", "terminal", when(approved=True)),
            ("review", "revise", default),
            ("revise", "review"),
        )
        .with_state(idea="x")
        .with_entrypoint("gen")
        .build()
    )
    node, result, state = app.run(halt_before=["review"])
    assert node.name == "review" and result is None
    node, result, state = app.run(halt_after=["terminal"], inputs={"feedback": "ok"})
    assert node.name == "terminal", node.name
    assert result == {"script": "about x"}, result
    assert app.state["approved"] is True
    assert app.get_next_action() is None, app.get_next_action()
    assert app.sequence_id == 2, app.sequence_id  # gen=0, review=1, terminal=2


check("basic app + halt semantics", basic_app)


def loop_and_inputs():
    @action(reads=[], writes=["prompt"])
    def human(state: State, prompt: str) -> State:
        return state.update(prompt=prompt)

    @action(reads=["prompt"], writes=["reply"])
    def bot(state: State) -> State:
        return state.update(reply=state["prompt"].upper())

    app = (
        ApplicationBuilder()
        .with_actions(human, bot)
        .with_transitions(("human", "bot"), ("bot", "human"))
        .with_state()
        .with_entrypoint("human")
        .build()
    )
    node, _, state = app.run(halt_before=["human"], inputs={"prompt": "hi"})
    assert node.name == "human" and state["reply"] == "HI"
    node, _, state = app.run(halt_before=["human"], inputs={"prompt": "yo"})
    assert state["reply"] == "YO"


check("chat loop (inputs apply to first action only)", loop_and_inputs)


# ---------------------------------------------------------------- 4. bind / optional inputs / tags
def bind_and_tags():
    @action(reads=["x"], writes=["y"], tags=["math"])
    def add(state: State, by: int, note: Optional[str] = None) -> State:
        return state.update(y=state["x"] + by, note=note or "-")

    app = (
        ApplicationBuilder()
        .with_actions(add.bind(by=3), result=Result("y"))
        .with_transitions(("add", "result"))
        .with_state(x=1)
        .with_entrypoint("add")
        .build()
    )
    app.run(halt_after=["result"])
    assert app.state["y"] == 4 and app.state["note"] == "-"
    graph = app.graph
    assert len(graph.get_actions_by_tag("math")) == 1
    # tag-based halt (tag must not be the entrypoint -- at least one step always runs)
    @action(reads=[], writes=["seed"])
    def seed(state: State) -> State:
        return state.update(seed=1)

    app2 = (
        ApplicationBuilder()
        .with_actions(seed, add.bind(by=1), result=Result("y"))
        .with_transitions(("seed", "add"), ("add", "result"))
        .with_state(x=1)
        .with_entrypoint("seed")
        .build()
    )
    node, result, _ = app2.run(halt_before=["@tag:math"])
    assert node.name == "add" and result is None, (node, result)


check("bind / optional inputs / tags", bind_and_tags)


# ---------------------------------------------------------------- 5. class-based action + inputs property
def class_action():
    class Counter(Action):
        def __init__(self, step: int = 1):
            super().__init__()
            self._step = step

        @property
        def reads(self):
            return ["count"]

        def run(self, state: State, bonus: int) -> dict:
            return {"count": state["count"] + self._step + bonus}

        @property
        def writes(self):
            return ["count"]

        def update(self, result: dict, state: State) -> State:
            return state.update(**result)

        @property
        def inputs(self):
            return ["bonus"]

        def is_async(self):
            return False

    app = (
        ApplicationBuilder()
        .with_actions(count=Counter(2), out=Result("count"))
        .with_transitions(("count", "out"))
        .with_state(count=0)
        .with_entrypoint("count")
        .build()
    )
    _, result, state = app.run(halt_after=["out"], inputs={"bonus": 3})
    assert state["count"] == 5 and result == {"count": 5}


check("class-based action", class_action)


# ---------------------------------------------------------------- 6. streaming action
def streaming():
    @streaming_action(reads=["q"], writes=["out"])
    def stream(state: State) -> Generator:
        buf = []
        for ch in "abc":
            buf.append(ch)
            yield {"chunk": ch}, None
        full = "".join(buf)
        yield {"chunk": full}, state.update(out=full)

    app = (
        ApplicationBuilder()
        .with_actions(stream, result=Result("out"))
        .with_transitions(("stream", "result"))
        .with_state(q="x")
        .with_entrypoint("stream")
        .build()
    )
    node, container = app.stream_result(halt_after=["stream"])
    chunks = list(container)
    assert chunks == [{"chunk": "a"}, {"chunk": "b"}, {"chunk": "c"}], chunks
    result, state = container.get()
    assert result["chunk"] == "abc" and state["out"] == "abc"


check("streaming action", streaming)


# ---------------------------------------------------------------- 7. async app
def async_app():
    @action(reads=["x"], writes=["y"])
    async def astep_action(state: State) -> State:
        await asyncio.sleep(0)
        return state.update(y=state["x"] + 1)

    async def main():
        app = await (
            ApplicationBuilder()
            .with_actions(astep_action, result=Result("y"))
            .with_transitions(("astep_action", "result"))
            .with_state(x=1)
            .with_entrypoint("astep_action")
            .abuild()
        )
        node, result, state = await app.arun(halt_after=["result"])
        assert state["y"] == 2
        async for node, result, state in app.aiterate(halt_after=["result"]):
            pass

    asyncio.run(main())


check("async app", async_app)


# ---------------------------------------------------------------- 8. persistence
def persistence():
    p = InMemoryPersister()
    p.initialize()

    @action(reads=["n"], writes=["n"])
    def bump(state: State) -> State:
        return state.increment(n=1)

    def build(persister, app_id):
        return (
            ApplicationBuilder()
            .with_actions(bump)
            .with_transitions(("bump", "bump"))
            .initialize_from(
                persister,
                resume_at_next_action=True,
                default_state={"n": 0},
                default_entrypoint="bump",
            )
            .with_state_persister(persister)
            .with_identifiers(app_id=app_id, partition_key="user-1")
            .build()
        )

    app = build(p, "app-1")
    app.step()
    app.step()
    assert app.state["n"] == 2
    reloaded = build(p, "app-1")
    assert reloaded.state["n"] == 2, reloaded.state
    assert reloaded.get_next_action().name == "bump"
    assert p.list_app_ids("user-1") == ["app-1"]
    # fork
    forked = (
        ApplicationBuilder()
        .with_actions(bump)
        .with_transitions(("bump", "bump"))
        .initialize_from(
            p,
            resume_at_next_action=True,
            default_state={},
            default_entrypoint="bump",
            fork_from_app_id="app-1",
            fork_from_partition_key="user-1",
            fork_from_sequence_id=1,
        )
        .with_identifiers(app_id="app-2")
        .build()
    )
    # fork_from_sequence_id=1 -> state as persisted *after* step 1 (n == 2)
    assert forked.state["n"] == 2, forked.state
    assert forked.parent_pointer.app_id == "app-1"
    assert forked.parent_pointer.sequence_id == 1

    # sqlite
    db_path = os.path.join(tempfile.gettempdir(), "burr_verify.sqlite")
    sp = SQLitePersister.from_values(db_path=db_path, table_name="burr_state")
    sp.initialize()
    app_id = f"sqlite-check-{uuid.uuid4()}"  # UNIQUE(partition_key, app_id, sequence_id, position)
    sp.save("user-1", app_id, 1, "bump", State({"n": 7}), "completed")
    data = sp.load("user-1", app_id)
    assert data["state"].get_all() == {"n": 7}, data
    assert data["position"] == "bump" and data["status"] == "completed", data
    sp.cleanup()


check("persistence (in-memory + sqlite + fork)", persistence)


# ---------------------------------------------------------------- 9. pydantic typing
def typing():
    class S(BaseModel):
        count: int = 0
        hist: list = []

    ts = PydanticTypingSystem(S)

    @action.pydantic(reads=["count"], writes=["count"])
    def inc(state: S) -> S:
        state.count += 1
        return state

    app = (
        ApplicationBuilder()
        .with_actions(inc)
        .with_transitions(("inc", "inc"))
        .with_typing(ts)
        .with_state(S())
        .with_entrypoint("inc")
        .build()
    )
    app.step()
    assert app.state.data.count == 1, app.state.data
    assert isinstance(app.state.data, S)


check("pydantic typing", typing)


# ---------------------------------------------------------------- 10. context injection + tracer
def context_and_tracer():
    seen = {}

    @action(reads=["x"], writes=["x"])
    def probe(state: State, __context: ApplicationContext, __tracer: TracerFactory) -> State:
        seen["app_id"] = __context.app_id
        seen["pk"] = __context.partition_key
        seen["seq"] = __context.sequence_id
        seen["action"] = __context.action_name
        with __tracer("inner") as t:
            t.log_attributes(foo="bar")
        return state.update(x=state["x"] + 1)

    app = (
        ApplicationBuilder()
        .with_actions(probe)
        .with_transitions(("probe", "probe"))
        .with_state(x=0)
        .with_entrypoint("probe")
        .with_identifiers(app_id="ctx-app", partition_key="pk-1")
        .build()
    )
    app.step()
    assert seen["app_id"] == "ctx-app" and seen["pk"] == "pk-1"
    assert seen["action"] == "probe"
    assert ApplicationContext.get() is None  # outside of a step


check("context + tracer", context_and_tracer)


# ---------------------------------------------------------------- 11. graph api + validation
def graph_api():
    @action(reads=["a"], writes=["b"])
    def a(state: State) -> State:
        return state.update(b=state["a"])

    g = GraphBuilder().with_actions(a).with_transitions(("a", "a")).build()
    app = (
        ApplicationBuilder()
        .with_graph(g)
        .with_state(a=1)
        .with_entrypoint("a")
        .build()
    )
    app.step()
    assert app.state["b"] == 1
    assert g.get_action("a") is not None
    # duplicate action names across graphs raise
    try:
        GraphBuilder().with_graph(g).with_actions(a=a).build()
        raise AssertionError("should have raised duplicate")
    except ValueError:
        pass
    # transition to unknown action raises
    try:
        GraphBuilder().with_actions(a=a).with_transitions(("a", "nope")).build()
        raise AssertionError("should have raised")
    except ValueError:
        pass
    # redundant default transition raises
    try:
        GraphBuilder().with_actions(a=a, out=Result("b")).with_transitions(
            ("a", "out"), ("a", "out", default)
        ).build()
        raise AssertionError("should have raised redundant")
    except ValueError:
        pass
    # missing action / no actions
    try:
        GraphBuilder().with_transitions().build()
        raise AssertionError("should have raised empty actions")
    except ValueError:
        pass


check("graph api + build-time validation", graph_api)


# ---------------------------------------------------------------- 12. tracker (local, offline filesystem)
def tracker():
    from burr.tracking.client import LocalTrackingClient

    c = LocalTrackingClient(project="docs-check")
    assert c.DEFAULT_STORAGE_DIR == "~/.burr"

    @action(reads=["x"], writes=["x"])
    def noop(state: State) -> State:
        return state

    app = (
        ApplicationBuilder()
        .with_actions(noop)
        .with_transitions(("noop", "noop"))
        .with_state(x=1)
        .with_entrypoint("noop")
        .with_tracker(c)
        .with_identifiers(app_id="docs-check-app")
        .build()
    )
    app.step()
    # list_app_ids is a stub in LocalTrackingClient (returns []) -- load() is what works
    assert c.list_app_ids(None) == []
    loaded = c.load(None, "docs-check-app")
    assert loaded is not None and loaded["state"].get("x") == 1, loaded


check("local tracker", tracker)


# ---------------------------------------------------------------- 13. parallelism (map states)
def parallelism():
    from burr.core.parallelism import MapStates
    from burr.core.action import create_action

    @action(reads=["p"], writes=["r"])
    def double(state: State) -> State:
        return state.update(r=state["p"] * 2)

    named_double = create_action(double, "double")

    class M(MapStates):
        def action(self, state, inputs):
            return named_double

        def states(self, state, context, inputs):
            for p in state["ps"]:
                yield state.update(p=p)

        def reduce(self, state, states):
            return state.update(all=[s["r"] for s in states])

        @property
        def reads(self):
            return ["ps"]

        @property
        def writes(self):
            return ["all"]

    app = (
        ApplicationBuilder()
        .with_actions(m=M(), result=Result("all"))
        .with_transitions(("m", "result"))
        .with_state(ps=[1, 2, 3])
        .with_entrypoint("m")
        .build()
    )
    app.run(halt_after=["result"])
    assert app.state["all"] == [2, 4, 6], app.state["all"]


check("parallelism MapStates", parallelism)


# ---------------------------------------------------------------- 14. recursion / spawning parent
def recursion():
    from burr.core import action as act

    @act(reads=["items"], writes=["done"])
    def run_sub(state: State, __context: ApplicationContext) -> State:
        results = []
        for i in state["items"]:
            @act(reads=["v"], writes=["v"])
            def leaf(state: State) -> State:
                return state

            sub = (
                ApplicationBuilder()
                .with_actions(leaf)
                .with_transitions(("leaf", "leaf"))
                .with_state(v=i)
                .with_entrypoint("leaf")
                .with_spawning_parent(__context.app_id, __context.sequence_id, __context.partition_key)
                .build()
            )
            sub.step()
            results.append(sub.state["v"])
        return state.update(done=results)

    app = (
        ApplicationBuilder()
        .with_actions(run_sub)
        .with_transitions(("run_sub", "run_sub"))
        .with_state(items=[1, 2])
        .with_entrypoint("run_sub")
        .build()
    )
    app.step()
    assert app.state["done"] == [1, 2]
    assert app.spawning_parent_pointer is None


check("recursion / spawning parent", recursion)


# ---------------------------------------------------------------- 15. hooks
def hooks():
    from burr.lifecycle import PostRunStepHook, PreRunStepHook

    log = []

    class Printer(PostRunStepHook, PreRunStepHook):
        def pre_run_step(self, *, state, action, **kw):
            log.append(("pre", action.name))

        def post_run_step(self, *, state, action, result, sequence_id, exception, **kw):
            log.append(("post", action.name, result))

    @action(reads=["x"], writes=["x"])
    def inc(state: State) -> State:
        return state.update(x=state["x"] + 1)

    app = (
        ApplicationBuilder()
        .with_actions(inc)
        .with_transitions(("inc", "inc"))
        .with_state(x=0)
        .with_entrypoint("inc")
        .with_hooks(Printer())
        .build()
    )
    app.step()
    assert log == [("pre", "inc"), ("post", "inc", {})], log


check("hooks", hooks)


# ---------------------------------------------------------------- 16. visualize (graphviz python pkg)
def visualize():
    import graphviz  # python package

    @action(reads=["x"], writes=["y"])
    def a(state: State) -> State:
        return state.update(y=state["x"])

    app = (
        ApplicationBuilder()
        .with_actions(a)
        .with_transitions(("a", "a"))
        .with_state(x=1)
        .with_entrypoint("a")
        .build()
    )
    dot = app.visualize(include_conditions=True, include_state=True)
    assert isinstance(dot, graphviz.Digraph)
    try:
        dot.render(".docs_check/graph", format="png")
        print("     (graphviz binary available -> png written)")
    except Exception as e:
        print(f"     graphviz binary not installed: {e} (dot object still works)")


check("visualize", visualize)

print()
if FAILS:
    print("FAILURES:")
    for name, err in FAILS:
        print(" -", name, err)
    sys.exit(1)
print("ALL CHECKS PASSED")
