"""Thread-safe, bounded, process-bound task storage."""

from __future__ import annotations

from threading import RLock
from uuid import uuid4

from .models import Task

DEFAULT_MAX_TASKS = 1000


class TaskStoreFullError(RuntimeError):
    """Raised when the store is at capacity and every task is still active."""


class TaskStore:
    """Hold tasks for the current process lifetime.

    The store is bounded. When it is full, the oldest *terminal* tasks are evicted
    to make room. Active tasks (anything not completed, failed, cancelled or
    interrupted) are never evicted; if no terminal task can be evicted, adding a
    task raises :class:`TaskStoreFullError`.
    """

    def __init__(self, max_tasks: int = DEFAULT_MAX_TASKS) -> None:
        if isinstance(max_tasks, bool) or not isinstance(max_tasks, int) or max_tasks < 1:
            raise ValueError("max_tasks must be a positive integer")
        self.max_tasks = max_tasks
        self._tasks: dict[str, Task] = {}
        self._lock = RLock()

    def __len__(self) -> int:
        with self._lock:
            return len(self._tasks)

    def _make_room(self) -> None:
        while len(self._tasks) >= self.max_tasks:
            terminal = [task for task in self._tasks.values() if task.is_terminal]
            if not terminal:
                raise TaskStoreFullError(
                    f"task store is full ({self.max_tasks} active tasks); "
                    "finish or cancel a task before creating another"
                )
            oldest = min(terminal, key=lambda item: item.created_at)
            del self._tasks[oldest.id]

    def create(self, description: str) -> Task:
        task = Task(id=f"task_{uuid4().hex}", description=description)
        with self._lock:
            self._make_room()
            self._tasks[task.id] = task
        return task

    def add(self, task: Task) -> Task:
        with self._lock:
            existing = self._tasks.get(task.id)
            if existing is task:
                return task
            if existing is not None:
                raise ValueError(f"task ID already exists: {task.id}")
            self._make_room()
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
