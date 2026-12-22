import json
import os

from burr.core import ApplicationBuilder, Result, State, action
from burr.tracking.client import LocalTrackingClient

c = LocalTrackingClient(project="docs-check-2")
print("project dir:", c.get_storage_path("docs-check-2", "~/.burr"))


@action(reads=["x"], writes=["y"])
def a(state: State) -> State:
    return state.update(y=state["x"])


app = (
    ApplicationBuilder()
    .with_actions(a, out=Result("y"))
    .with_transitions(("a", "out"))
    .with_state(x=1)
    .with_entrypoint("a")
    .with_tracker(c)
    .with_identifiers(app_id="a1", partition_key="u1")
    .build()
)
app.run(halt_after=["out"])

d = os.path.join(c.get_storage_path("docs-check-2", "~/.burr"), "a1")
print("files:", sorted(os.listdir(d)))
for line in [json.loads(l) for l in open(os.path.join(d, "log.jsonl"), encoding="utf-8")]:
    print(" ", line["type"], line.get("action"), line.get("state"))
print("graph.json:", json.load(open(os.path.join(d, "graph.json"), encoding="utf-8")))
print("metadata.json:", json.load(open(os.path.join(d, "metadata.json"), encoding="utf-8")))
print("load():", c.load("u1", "a1"))
print("app_log_exists:", c.app_log_exists("docs-check-2", "a1"))
