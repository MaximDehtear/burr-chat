"""Verified example 03: state persistence + fork (SQLite, no extra deps).

Run: python examples/03_persistence.py
"""
from burr.core import ApplicationBuilder, State, action
from burr.core.persistence import SQLitePersister


@action(reads=["n"], writes=["n"])
def bump(state: State) -> State:
    return state.increment(n=1)


persister = SQLitePersister.from_values(db_path="burr_state.sqlite", table_name="burr_state")
persister.initialize()  # REQUIRED: build() raises RuntimeError if not initialized


def build(app_id: str, fork_from: str = None, fork_seq: int = None):
    builder = (
        ApplicationBuilder()
        .with_actions(bump)
        .with_transitions(("bump", "bump"))
        .initialize_from(
            persister,
            resume_at_next_action=True,
            default_state={"n": 0},
            default_entrypoint="bump",
            fork_from_app_id=fork_from,
            fork_from_partition_key="user-1" if fork_from else None,
            fork_from_sequence_id=fork_seq,
        )
        .with_state_persister(persister)
        .with_identifiers(app_id=app_id, partition_key="user-1")
    )
    return builder.build()


# First run: two steps, state is saved after every step
app = build("app-1")
app.step()
app.step()
print("run 1:", app.state["n"], "sequence_id:", app.sequence_id)

# Restart with the same app_id -> resumes exactly where it left off
app2 = build("app-1")
print("resumed:", app2.state["n"], "next action:", app2.get_next_action().name)
app2.step()
print("after resume step:", app2.state["n"])

# Fork from a specific point in a prior run (does not modify the original).
# fork_from_* must be passed together with fork_from_app_id.
# Sequence 1 is the state saved *after* the second step of run 1 -> n == 2.
forked = build("app-2", fork_from="app-1", fork_seq=1)
print("forked at sequence_id=1:", forked.state["n"], "parent:", forked.parent_pointer)

# What a persister returns
record = persister.load("user-1", "app-1")
print("persisted record:", record)
print("app ids:", persister.list_app_ids("user-1"))

persister.cleanup()
