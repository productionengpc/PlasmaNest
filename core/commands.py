"""Undo/Redo Command Pattern for manual instance transforms, locks, sheet moves, and nesting."""

from __future__ import annotations

import copy
from abc import ABC, abstractmethod
from typing import List, Optional

from core.geometry import Transform2D
from core.layers import set_instance_locked
from core.models import Job
from core.parts import apply_instance_transform


class Command(ABC):
    description: str = ""

    @abstractmethod
    def execute(self, job: Job) -> None: ...

    @abstractmethod
    def undo(self, job: Job) -> None: ...


class TransformInstanceCommand(Command):
    def __init__(self, instance_id: str, new_transform: Transform2D, description: str = "Transform instance"):
        self.instance_id = instance_id
        self.new_transform = new_transform
        self.old_transform: Optional[Transform2D] = None
        self.description = description

    def execute(self, job: Job) -> None:
        inst = job.instances[self.instance_id]
        if self.old_transform is None:
            self.old_transform = inst.transform
        apply_instance_transform(job, self.instance_id, self.new_transform)

    def undo(self, job: Job) -> None:
        if self.old_transform is not None:
            apply_instance_transform(job, self.instance_id, self.old_transform)


class MoveInstanceSheetCommand(Command):
    def __init__(self, instance_id: str, new_sheet_id: Optional[str]):
        self.instance_id = instance_id
        self.new_sheet_id = new_sheet_id
        self.old_sheet_id: Optional[str] = None
        self.description = "Move instance to sheet"

    def execute(self, job: Job) -> None:
        inst = job.instances[self.instance_id]
        self.old_sheet_id = inst.sheet_id
        inst.sheet_id = self.new_sheet_id

    def undo(self, job: Job) -> None:
        job.instances[self.instance_id].sheet_id = self.old_sheet_id


class LockInstanceCommand(Command):
    def __init__(self, instance_id: str, locked: bool):
        self.instance_id = instance_id
        self.locked = locked
        self.old_locked: Optional[bool] = None
        self.description = "Lock/Unlock instance"

    def execute(self, job: Job) -> None:
        self.old_locked = job.instances[self.instance_id].locked
        set_instance_locked(job, self.instance_id, self.locked)

    def undo(self, job: Job) -> None:
        if self.old_locked is not None:
            set_instance_locked(job, self.instance_id, self.old_locked)


class JobSnapshotCommand(Command):
    """Undoable snapshot command for batch operations such as Nest / Re-nest."""

    def __init__(self, before_dict: dict, after_dict: dict, description: str = "Nest"):
        self.before_dict = before_dict
        self.after_dict = after_dict
        self.description = description

    def _apply(self, job: Job, snap: dict) -> None:
        restored = Job.from_dict(snap)
        job.sheets = restored.sheets
        job.instances = restored.instances
        job.layers = restored.layers

    def execute(self, job: Job) -> None:
        self._apply(job, self.after_dict)

    def undo(self, job: Job) -> None:
        self._apply(job, self.before_dict)


class CommandStack:
    def __init__(self, max_depth: int = 100):
        self._undo: List[Command] = []
        self._redo: List[Command] = []
        self._max_depth = max_depth

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def execute(self, job: Job, cmd: Command) -> None:
        cmd.execute(job)
        self._undo.append(cmd)
        if len(self._undo) > self._max_depth:
            self._undo.pop(0)
        self._redo.clear()

    def push_executed(self, cmd: Command) -> None:
        self._undo.append(cmd)
        if len(self._undo) > self._max_depth:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self, job: Job) -> Optional[Command]:
        if not self._undo:
            return None
        cmd = self._undo.pop()
        cmd.undo(job)
        self._redo.append(cmd)
        return cmd

    def redo(self, job: Job) -> Optional[Command]:
        if not self._redo:
            return None
        cmd = self._redo.pop()
        cmd.execute(job)
        self._undo.append(cmd)
        return cmd

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()

