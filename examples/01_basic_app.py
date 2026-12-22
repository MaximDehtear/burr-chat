"""Verified example 01: minimal application, step/iterate/run, halt semantics.

Run: python examples/01_basic_app.py
"""
from burr.core import ApplicationBuilder, Result, State, action, default, when


@action(reads=["idea"], writes=["script"])
def generate_script(state: State) -> State:
    # A function-based action can return just the new state,
    # or a tuple (result, state) -- result is what shows up in the UI/test cases.
    result = {"script": f"Story about {state['idea']}"}
    return result, state.update(**result)


@action(reads=[], writes=["approved", "feedback"])
def review(state: State, feedback: str) -> State:
    # `feedback` is a runtime input: it is NOT read from state,
    # it must be supplied through inputs={...} on step/run/iterate.
    # It must be written to state here so a later action can read it.
    return state.update(approved=feedback == "ok", feedback=feedback)


@action(reads=["script", "feedback"], writes=["script"])
def revise_script(state: State) -> State:
    return state.update(script=f"{state['script']}\nRevision: {state['feedback']}")


app = (
    ApplicationBuilder()
    .with_actions(generate_script, review, revise_script, terminal=Result("script"))
    .with_transitions(
        ("generate_script", "review"),
        ("review", "terminal", when(approved=True)),
        ("review", "revise_script", default),
        ("revise_script", "review"),
    )
    .with_state(idea="A robot on Mars")
    .with_entrypoint("generate_script")
    .build()
)

# --- step(): one action at a time -------------------------------------------
node, result, state = app.step()
print("step 1:", node.name, result, "->", app.state["script"])
print("next action:", app.get_next_action().name)

# --- run(halt_before=...): stop BEFORE an action that needs a human ---------
# IMPORTANT: run()/iterate() always execute at least ONE action before testing
# halt conditions. `review` is already the next action here, so it runs and
# therefore needs its input. Pass inputs for whatever actually executes.
node, result, state = app.run(halt_before=["review"], inputs={"feedback": "make it sadder"})
print("first run stopped at:", node.name, "| result:", result)

# --- loop: each run() consumes inputs for its FIRST action only -------------
for feedback in ["make it shorter", "ok"]:
    node, result, state = app.run(
        halt_before=["review"],
        halt_after=["terminal"],
        inputs={"feedback": feedback},
    )
    print(f"feedback={feedback!r} -> stopped at {node.name}, script={state['script']!r}")
    if node.name == "terminal":
        break

print("final state:", app.state.get_all())
print("graph:", [a.name for a in app.graph.actions])
