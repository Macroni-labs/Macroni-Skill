"""Thread-safe process-bound task storage."""

from __future__ import annotations

from threading import RLock
from uuid import uuid4

from .models import Task


class TaskStore:
    """Store tasks in the current process lifetime; MCP and SDK entrypoints are separate."""

    def __init__(self) -> None:
        self._tasks: dict[str, Task] = {}
        self._lock = RLock()

    def create(self, description: str) -> Task:
        task = Task(id=f"task_{uuid4().hex}", description=description)
        with self._lock:
            self._tasks[task.id] = task
        return task

    def add(self, task: Task) -> Task:
        with self._lock:
            self._tasks[task.id] = task
        return task

    def get(self, task_id: str) -> Task:
        with self._lock:
            task = self._tasks.get(task_id)
        if task is None:
            raise KeyError(f"unknown task ID: {task_id}")
        return task

    def list(self) -> tuple[Task, ...]:
        with self._lock:
            return tuple(sorted(self._tasks.values(), key=lambda item: item.created_at))
