"""Milestone 6 tests: persistent workflows, history, recovery, SDK and MCP."""

import os
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import server
from macro_recorder import ComputerController, SecurityEngine
from macro_recorder.autonomy import StepState, Task, TaskState, TaskStep
from macro_recorder.workflows import (
    WorkflowConflictError,
    WorkflowError,
    WorkflowNotFoundError,
    WorkflowStorageError,
    WorkflowStore,
)
from macroni import Macroni, MacroniOptions

SIMPLE = [
    {"id": "shot", "action": "screenshot"},
    {"id": "pause", "action": "wait", "parameters": {"seconds": 0.01}, "dependencies": ["shot"]},
]


@contextmanager
def sqlite_connection(path):
    """Commit test queries and always release SQLite file handles (including on Windows)."""
    connection = sqlite3.connect(path)
    try:
        with connection:
            yield connection
    finally:
        connection.close()


class Backend:
    def __init__(self):
        self.events = []

    def grab_screen(self):
        return Image.new("RGB", (80, 60), "white")

    def glide_to(self, x, y, fast=False):
        self.events.append(("move", x, y))

    def mouse_button(self, button, down, x, y, clicks=1):
        self.events.append(("mouse", button, down, x, y, clicks))

    def key_event(self, data, down):
        self.events.append(("key", data, down))

    def front_app(self):
        return "Example"

    def scroll(self, x, y, dx, dy):
        self.events.append(("scroll", x, y, dx, dy))


class WorkflowTestCase(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._dir.cleanup)
        self.db = str(Path(self._dir.name) / "workflows.sqlite3")
        self.backend = Backend()

    def client(self, **security):
        return Macroni(
            controller=ComputerController(self.backend, (80, 60)),
            security=SecurityEngine(**security),
            config=MacroniOptions(workflow_database=self.db),
        )


class StorageTests(WorkflowTestCase):
    def test_database_is_created_versioned_and_private(self):
        WorkflowStore(self.db).create_workflow("w", SIMPLE)
        with sqlite_connection(self.db) as connection:
            self.assertEqual(connection.execute("PRAGMA user_version").fetchone()[0], 1)
        if os.name != "nt":
            self.assertEqual(Path(self.db).stat().st_mode & 0o077, 0)

    def test_workflows_persist_across_store_instances(self):
        created = WorkflowStore(self.db).create_workflow(
            "daily", SIMPLE, "desc", {"tags": ["a"], "default_timeout_seconds": 12}
        )
        loaded = WorkflowStore(self.db).get_workflow("daily")
        self.assertEqual(loaded.id, created.id)
        self.assertEqual(loaded.config["tags"], ["a"])
        self.assertEqual(loaded.steps[0]["timeout_seconds"], 12.0)
        self.assertEqual(WorkflowStore(self.db).get_workflow(created.id).name, "daily")

    def test_create_list_update_delete_and_conflicts(self):
        store = WorkflowStore(self.db)
        first = store.create_workflow("one", SIMPLE)
        store.create_workflow("two", SIMPLE)
        self.assertEqual([w.name for w in store.list_workflows()], ["one", "two"])
        with self.assertRaises(WorkflowConflictError):
            store.create_workflow("one", SIMPLE)
        updated = store.update_workflow("one", description="new", expected_revision=1)
        self.assertEqual((updated.revision, updated.description), (2, "new"))
        with self.assertRaises(WorkflowConflictError):
            store.update_workflow("one", description="x", expected_revision=1)
        with self.assertRaises(WorkflowConflictError):
            store.update_workflow("one", name="two")
        store.delete_workflow(first.id)
        with self.assertRaises(WorkflowNotFoundError):
            store.get_workflow("one")

    def test_invalid_definitions_are_rejected(self):
        store = WorkflowStore(self.db)
        bad = [
            ("", SIMPLE),
            ("../evil", SIMPLE),
            ("ok", []),
            ("ok", "steps"),
            ("ok", [{"action": "observe", "approval_token": "secret"}]),
            ("ok", [{"action": "click", "parameters": {"x": 1}}]),
            ("ok", [{"action": "click", "parameters": {"x": 1, "y": 1}, "max_retries": 2}]),
            ("ok", [{"id": "a", "action": "observe", "dependencies": ["a"]}]),
        ]
        for name, steps in bad:
            with self.subTest(name=name, steps=steps), self.assertRaises(WorkflowError):
                store.create_workflow(name, steps)
        with self.assertRaises(WorkflowError):
            store.create_workflow("ok", SIMPLE, config={"unknown": 1})
        with self.assertRaises(WorkflowError):
            store.create_workflow("ok", SIMPLE, config={"default_timeout_seconds": -1})

    def test_workflow_count_is_bounded(self):
        store = WorkflowStore(self.db, max_workflows=2)
        store.create_workflow("a", SIMPLE)
        store.create_workflow("b", SIMPLE)
        with self.assertRaises(WorkflowConflictError):
            store.create_workflow("c", SIMPLE)

    def test_corrupted_and_newer_databases_fail_safely(self):
        Path(self.db).write_bytes(b"this is not a sqlite database" * 50)
        with self.assertRaises(WorkflowStorageError):
            WorkflowStore(self.db).list_workflows()
        newer = str(Path(self._dir.name) / "newer.sqlite3")
        with sqlite_connection(newer) as connection:
            connection.execute("PRAGMA user_version = 99")
        with self.assertRaisesRegex(WorkflowStorageError, "newer"):
            WorkflowStore(newer).list_workflows()

    @unittest.skipIf(os.name == "nt", "POSIX permissions and symlinks")
    def test_symlinked_or_shared_locations_are_refused(self):
        target = Path(self._dir.name) / "target.sqlite3"
        target.write_bytes(b"")
        link = Path(self._dir.name) / "link.sqlite3"
        link.symlink_to(target)
        with self.assertRaises(WorkflowStorageError):
            WorkflowStore(link).list_workflows()
        shared = Path(self._dir.name) / "shared"
        shared.mkdir(mode=0o755)
        shared.chmod(0o755)
        with self.assertRaises(WorkflowStorageError):
            WorkflowStore(shared / "w.sqlite3").list_workflows()

    def test_run_history_is_bounded_and_keeps_active_runs(self):
        store = WorkflowStore(self.db, max_runs=3)
        workflow = store.create_workflow("w", SIMPLE)
        active = store.create_run(workflow, "t0")  # stays 'ready' (active)
        for index in range(5):
            run_id = store.create_run(workflow, f"t{index + 1}")
            task = Task(id="t", description="d", state=TaskState.COMPLETED)
            store.save_snapshot(run_id, task)
            time.sleep(0.002)
        runs = store.list_runs()
        self.assertEqual(len(runs), 3)
        self.assertIn(active, [r.id for r in runs])
        self.assertEqual(store.get_run(active).state, "ready")


class StateSetTests(WorkflowTestCase):
    def test_sql_state_sets_match_model_constants(self):
        from macro_recorder.workflows.models import ACTIVE_RUN_STATES, TERMINAL_RUN_STATES

        store = WorkflowStore(self.db)
        for state in sorted(ACTIVE_RUN_STATES | TERMINAL_RUN_STATES):
            workflow = store.create_workflow(f"w-{state}", SIMPLE)
            run_id = store.create_run(workflow, None)
            with sqlite_connection(self.db) as connection:
                connection.execute("UPDATE runs SET state=? WHERE id=?", (state, run_id))
            if state in ACTIVE_RUN_STATES:
                with self.assertRaises(WorkflowConflictError, msg=state):
                    store.delete_workflow(workflow.id)
            else:
                store.delete_workflow(workflow.id)  # terminal runs do not block deletion
        remaining = {run.state for run in store.list_runs()}
        self.assertEqual(remaining, set(ACTIVE_RUN_STATES) | set(TERMINAL_RUN_STATES))
        self.assertEqual(store.clear_history(), len(TERMINAL_RUN_STATES))
        self.assertEqual({run.state for run in store.list_runs()}, set(ACTIVE_RUN_STATES))
        self.assertEqual(store.recover_interrupted(), len(ACTIVE_RUN_STATES))


class ExecutionTests(WorkflowTestCase):
    def test_run_uses_task_engine_and_persists_history(self):
        with self.client() as client:
            client.workflows.create("demo", SIMPLE)
            run = client.workflows.run("demo")
            self.assertEqual(run.state, "completed")
            self.assertEqual([s["state"] for s in run.steps], ["succeeded", "succeeded"])
            self.assertEqual(run.workflow_name, "demo")
            history = client.workflows.history("demo")
            self.assertEqual([r.id for r in history], [run.id])
            self.assertEqual(client.workflows.status(run.id).state, "completed")

    def test_history_and_workflows_survive_restart(self):
        with self.client() as client:
            client.workflows.create("demo", SIMPLE)
            run_id = client.workflows.run("demo").id
        with self.client() as fresh:
            self.assertEqual([w.name for w in fresh.workflows.list()], ["demo"])
            self.assertEqual(fresh.workflows.status(run_id).state, "completed")
            self.assertEqual(fresh.workflows.run("demo").state, "completed")
            self.assertEqual(len(fresh.workflows.history("demo")), 2)

    def test_security_still_gates_workflow_input_actions(self):
        with self.client() as client:
            client.workflows.create(
                "click", [{"id": "c", "action": "click", "parameters": {"x": 5, "y": 5}}]
            )
            run = client.workflows.run("click")
            self.assertEqual(run.state, "failed")
            self.assertEqual(run.steps[0]["state"], "failed")
            self.assertEqual(run.steps[0]["error"]["code"], "action_failed")
            self.assertFalse([e for e in self.backend.events if e[0] == "mouse"])

    def test_emergency_stop_blocks_workflow_runs(self):
        with self.client() as client:
            client.workflows.create("demo", SIMPLE)
            client.emergency_stop()
            run = client.workflows.run("demo")
            self.assertEqual(run.state, "failed")
            self.assertEqual(run.error["code"], "emergency_stop")

    def test_step_parameters_and_tokens_are_not_stored_in_history(self):
        marker = "SECRET_MARKER_12345"
        with self.client() as client:
            client.workflows.create(
                "s", [{"id": "f", "action": "find_text", "parameters": {"text": marker}}]
            )
            client.workflows.run("s", {"f": "token-should-not-persist"})
        with sqlite_connection(self.db) as connection:
            for table in ("runs", "run_steps", "run_verifications", "run_retries"):
                rows = connection.execute(f"SELECT * FROM {table}").fetchall()  # noqa: S608
                dump = str(rows)
                self.assertNotIn(marker, dump, table)
                self.assertNotIn("token-should-not-persist", dump, table)

    def test_verification_and_retry_history_are_recorded(self):
        steps = [
            {
                "id": "v",
                "action": "verify",
                "parameters": {
                    "kind": "text_present",
                    "text": "never on screen",
                    "timeout_seconds": 0.01,
                    "poll_seconds": 0.01,
                },
                "allow_retry": True,
                "max_retries": 1,
            }
        ]
        with self.client() as client:
            client.workflows.create("v", steps)
            run = client.workflows.run("v")
            self.assertEqual(run.state, "failed")
            self.assertEqual(len(run.retries), 1)
            self.assertEqual(run.retries[0]["step_id"], "v")
            self.assertEqual(run.verification_results[0]["outcome"], "timeout")

    def test_pause_and_resume_a_run(self):
        steps = [
            {"id": "a", "action": "screenshot"},
            {"id": "b", "action": "wait", "parameters": {"seconds": 0.3}},
            {"id": "c", "action": "screenshot"},
        ]
        with self.client() as client:
            client.workflows.create("p", steps)
            holder = {}
            thread = threading.Thread(target=lambda: holder.update(run=client.workflows.run("p")))
            thread.start()
            time.sleep(0.1)
            run_id = client.workflows.history("p")[0].id
            client.workflows.pause(run_id)
            thread.join(5)
            self.assertEqual(holder["run"].state, "paused")
            self.assertEqual(client.workflows.status(run_id).steps[2]["state"], "pending")
            resumed = client.workflows.resume(run_id)
            self.assertEqual(resumed.state, "completed")

    def test_cancel_a_paused_run(self):
        with self.client() as client:
            client.workflows.create("c", SIMPLE)
            manager = client.workflows._mgr()
            run_id = manager.store.create_run(manager.load("c"), None)
            with self.assertRaises(WorkflowConflictError):
                client.workflows.cancel(run_id)  # no live task for this run

    def test_failed_start_does_not_leak_task_slots(self):
        with self.client() as client:
            client.workflows.create("demo", SIMPLE)
            manager = client.workflows._mgr()
            manager.store.create_run = lambda *a, **k: (_ for _ in ()).throw(
                WorkflowStorageError("disk full")
            )
            with self.assertRaises(WorkflowStorageError):
                client.workflows.run("demo")
            self.assertTrue(all(t.is_terminal for t in client.tasks._store.list()))


class RecoveryAndMemoryTests(WorkflowTestCase):
    def test_interrupted_runs_are_marked_never_auto_resumed(self):
        store = WorkflowStore(self.db)
        workflow = store.create_workflow("w", SIMPLE)
        run_id = store.create_run(workflow, "task_gone")
        step = TaskStep(id="shot", action="screenshot", state=StepState.RUNNING)
        store.save_snapshot(
            run_id, Task(id="task_gone", description="d", steps=[step], state=TaskState.RUNNING)
        )
        with self.client() as client:
            manager = client.workflows._mgr()
            self.assertEqual(manager.recover(), 1)
            self.assertEqual(manager.recover(), 0)  # idempotent
            run = client.workflows.status(run_id)
            self.assertEqual(run.state, "interrupted")
            self.assertEqual(run.steps[0]["state"], "failed")
            self.assertEqual(run.steps[0]["error"]["code"], "interrupted_unknown_outcome")
            with self.assertRaises(WorkflowConflictError):
                client.workflows.resume(run_id)
            memory = client.workflows.memory("w")
            self.assertEqual(memory["recent_failures"][0]["state"], "interrupted")

    def test_delete_requires_confirmation_and_respects_active_runs(self):
        with self.client() as client:
            client.workflows.create("demo", SIMPLE)
            with self.assertRaises(WorkflowConflictError):
                client.workflows.delete("demo")
            manager = client.workflows._mgr()
            run_id = manager.store.create_run(manager.load("demo"), None)
            manager.store.save_snapshot(
                run_id, Task(id="t", description="d", state=TaskState.RUNNING)
            )
            with self.assertRaisesRegex(WorkflowConflictError, "active run"):
                client.workflows.delete("demo", confirm=True)

    def test_delete_keeps_or_removes_history_and_clear_history_spares_active(self):
        with self.client() as client:
            client.workflows.create("keep", SIMPLE)
            client.workflows.create("drop", SIMPLE)
            kept = client.workflows.run("keep").id
            client.workflows.run("drop")
            client.workflows.delete("keep", confirm=True)
            self.assertEqual(client.workflows.status(kept).workflow_id, None)
            client.workflows.delete("drop", confirm=True, delete_history=True)
            self.assertEqual([r.id for r in client.workflows.history()], [kept])
            manager = client.workflows._mgr()
            wf = manager.store.create_workflow("live", SIMPLE)
            live = manager.store.create_run(wf, None)
            with self.assertRaises(WorkflowConflictError):
                client.workflows.clear_history(None)
            self.assertEqual(client.workflows.clear_history(None, confirm=True), 1)
            self.assertEqual(client.workflows.status(live).state, "ready")

    def test_memory_summarises_outcomes_and_failures(self):
        with self.client() as client:
            client.workflows.create("m", SIMPLE, config={"tags": ["x"]})
            client.workflows.run("m")
            client.emergency_stop()
            client.workflows.run("m")
            memory = client.workflows.memory("m")
            self.assertEqual(memory["total_runs"], 2)
            self.assertEqual(memory["runs_by_state"], {"completed": 1, "failed": 1})
            self.assertEqual(memory["recent_failures"][0]["code"], "emergency_stop")
            self.assertIsNotNone(memory["last_success"])
            self.assertEqual(memory["config"]["tags"], ["x"])


class MCPWorkflowTests(WorkflowTestCase):
    def call(self, client, tool, /, **kwargs):
        manager = client.workflows._mgr()
        from unittest.mock import patch

        with patch.object(server, "_get_workflow_manager", return_value=manager):
            return getattr(server, tool)(**kwargs)

    def test_tool_round_trip(self):
        with self.client() as client:
            created = self.call(client, "create_workflow", name="mcp", steps=SIMPLE)
            self.assertEqual(created["name"], "mcp")
            listed = self.call(client, "list_workflows")
            self.assertEqual(len(listed["workflows"]), 1)
            self.assertEqual(self.call(client, "get_workflow", workflow="mcp")["revision"], 1)
            updated = self.call(client, "update_workflow", workflow="mcp", description="d")
            self.assertEqual(updated["revision"], 2)
            run = self.call(client, "run_workflow", workflow="mcp")
            self.assertEqual(run["state"], "completed")
            self.assertEqual(
                self.call(client, "get_workflow_run", run_id=run["id"])["state"], "completed"
            )
            self.assertEqual(len(self.call(client, "get_workflow_history")["runs"]), 1)
            self.assertEqual(
                self.call(client, "get_workflow_memory", workflow="mcp")["total_runs"], 1
            )
            with self.assertRaises(ToolError):
                self.call(client, "delete_workflow", workflow="mcp")
            self.assertEqual(
                self.call(client, "delete_workflow", workflow="mcp", confirm=True),
                {"deleted": True},
            )
            self.assertEqual(
                self.call(client, "clear_workflow_history", confirm=True), {"deleted_runs": 1}
            )

    def test_errors_become_structured_tool_errors(self):
        with self.client() as client:
            with self.assertRaises(ToolError):
                self.call(client, "get_workflow", workflow="missing")
            with self.assertRaises(ToolError):
                self.call(client, "create_workflow", name="x", steps=[{"action": "nope"}])
            with self.assertRaises(ToolError):
                self.call(client, "resume_workflow_run", run_id="run_missing")

    def test_mcp_run_cannot_bypass_approval(self):
        with self.client() as client:
            self.call(
                client,
                "create_workflow",
                name="typing",
                steps=[{"id": "t", "action": "type_text", "parameters": {"text": "hi"}}],
            )
            run = self.call(client, "run_workflow", workflow="typing")
            self.assertEqual(run["state"], "failed")
            self.assertFalse([e for e in self.backend.events if e[0] == "key"])


if __name__ == "__main__":
    unittest.main()
