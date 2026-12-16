"""Autosave, pre-operation backups, crash recovery detection, and error logging."""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
from typing import List, Optional

from app.jobs.storage import load_job, save_job_atomic
from core.models import Job


class RecoveryManager:
    """Manages session lockfile, atomic autosave snapshots, pre-op backups, and crash recovery."""

    def __init__(self, work_dir: str | Path):
        self.work_dir = Path(work_dir)
        self.work_dir.mkdir(parents=True, exist_ok=True)
        self.lock_file = self.work_dir / "session.lock"
        self.autosave_file = self.work_dir / "autosave.nestjob"
        self.backups_dir = self.work_dir / "backups"
        self.error_log_file = self.work_dir / "errors.log"

    def start_session(self) -> None:
        payload = {
            "pid": os.getpid(),
            "started_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        }
        self.lock_file.write_text(json.dumps(payload), encoding="utf-8")

    def end_session_cleanly(self) -> None:
        if self.lock_file.exists():
            self.lock_file.unlink()
        if self.autosave_file.exists():
            self.autosave_file.unlink()

    def needs_recovery(self) -> bool:
        """True if a previous session terminated abnormally and an autosave snapshot exists."""
        return self.lock_file.exists() and self.autosave_file.exists()

    def write_autosave(self, job: Job) -> Path:
        return save_job_atomic(job, self.autosave_file, revision_note="Autosave")

    def recover_job(self) -> Optional[Job]:
        if not self.autosave_file.exists():
            return None
        return load_job(self.autosave_file)

    def create_backup(self, job: Job, operation_name: str) -> Path:
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")
        safe_op = "".join(ch if ch.isalnum() else "_" for ch in operation_name)
        bpath = self.backups_dir / f"backup_{ts}_{safe_op}.nestjob"
        return save_job_atomic(job, bpath, revision_note=f"Pre-{operation_name} backup")

    def log_error(self, context: str, exc_or_msg: object) -> None:
        ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
        line = f"[{ts}] [{context}] {exc_or_msg}\n"
        with self.error_log_file.open("a", encoding="utf-8") as fh:
            fh.write(line)

