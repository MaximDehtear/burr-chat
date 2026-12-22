"""Verified example 02: human-in-the-loop with several handoff points.

The person stays OUTSIDE the graph. An action declares extra parameters
(runtime inputs); the app halts before that action, your code collects the
value, then calls run() again with inputs={...}.

Run: python examples/02_human_in_the_loop.py
"""
from burr.core import ApplicationBuilder, Result, State, action, default, when


@action(reads=[], writes=["task"])
def start(state: State, task: str) -> State:
    return state.update(task=task)


@action(reads=["task", "feedback"], writes=["draft"])
def agent_work(state: State) -> State:
    note = state.get("feedback", "")
    return state.update(draft=f"draft for: {state['task']} (note: {note})")


@action(reads=["draft"], writes=["approved", "feedback"])
def human_step(state: State, approved: bool, feedback: str = "") -> State:
    # `approved` is required, `feedback` is optional (has a default)
    return state.update(approved=approved, feedback=feedback)


@action(reads=["draft", "approved"], writes=["result"])
def finish(state: State) -> State:
    return state.update(result=state["draft"] if state["approved"] else None)


app = (
    ApplicationBuilder()
    .with_actions(start, agent_work, human_step, finish)
    .with_transitions(
        ("start", "agent_work"),
        ("agent_work", "human_step"),
        ("human_step", "finish", when(approved=True)),
        ("human_step", "agent_work", default),  # rejected -> redo the draft
    )
    .with_entrypoint("start")
    .build()
)

# 1) run until the graph needs a person
node, result, state = app.run(halt_before=["human_step"], inputs={"task": "thank-you note"})
print("stopped at:", node.name, "| result:", result)
print("draft ready for review:", state["draft"])
print("queued action (without running it):", app.get_next_action().name)

# 2) collect answers, resume. The FIRST action executed by a run() receives inputs.
#    Rejection sends the graph back through agent_work, so human_step is reached
#    again after at least one action has run -> halt_before fires.
answers = [(False, "too formal"), (False, "too short"), (True, "")]
while True:
    approved, feedback = answers.pop(0)
    node, result, state = app.run(
        halt_before=["human_step"],
        halt_after=["finish"],
        inputs={"approved": approved, "feedback": feedback},
    )
    print(f"approved={approved} -> stopped at {node.name}, draft={state['draft']!r}")
    if node.name == "finish":
        break

print("final draft:", state["draft"], "| result:", state["result"])

# --- tag-based halt ----------------------------------------------------------
@action(reads=["x"], writes=["y"], tags=["needs_human"])
def tagged(state: State, value: int) -> State:
    return state.update(y=state["x"] + value)

@action(reads=[], writes=["x"])
def seed(state: State) -> State:
    return state.update(x=1)

app2 = (
    ApplicationBuilder()
    .with_actions(seed, tagged, out=Result("y"))
    .with_transitions(("seed", "tagged"), ("tagged", "out"))
    .with_entrypoint("seed")
    .build()
)
node, result, state = app2.run(halt_before=["@tag:needs_human"])
print("tag halt:", node.name, result)
node, result, state = app2.run(halt_after=["out"], inputs={"value": 41})
print("tag resume:", node.name, result, state.get_all())
