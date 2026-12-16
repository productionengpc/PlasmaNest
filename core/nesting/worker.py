"""Multiprocessing nesting worker with progress reporting and <2s cancellation."""

from __future__ import annotations

import multiprocessing as mp
from typing import Optional, Sequence, Tuple

from core.models import Job
from core.nesting.engine import NestResult, nest_job


def _worker_entry(
    job_dict: dict,
    target_instance_ids: Optional[Sequence[str]],
    progress_q: mp.Queue,
    result_q: mp.Queue,
    cancel_event,
) -> None:
    try:
        job = Job.from_dict(job_dict)

        def on_progress(pct: int, msg: str) -> None:
            try:
                progress_q.put_nowait((pct, msg))
            except Exception:
                pass

        res = nest_job(
            job,
            target_instance_ids=target_instance_ids,
            progress_cb=on_progress,
            cancel_check=cancel_event.is_set,
        )
        result_q.put((res, job.to_dict() if res.success else None))
    except Exception as exc:
        result_q.put((NestResult(success=False, errors=[str(exc)]), None))


class NestingWorker:
    """Spawns a separate process to run nesting without blocking the UI thread."""

    def __init__(self, job: Job, target_instance_ids: Optional[Sequence[str]] = None):
        ctx = mp.get_context("spawn")
        self._ctx = ctx
        self._progress_q = ctx.Queue()
        self._result_q = ctx.Queue()
        self._cancel_event = ctx.Event()
        self._proc = ctx.Process(
            target=_worker_entry,
            args=(job.to_dict(), list(target_instance_ids) if target_instance_ids else None, self._progress_q, self._result_q, self._cancel_event),
            daemon=True,
        )

    def start(self) -> None:
        self._proc.start()

    def cancel(self) -> None:
        self._cancel_event.set()

    def is_alive(self) -> bool:
        return self._proc.is_alive()

    def poll_progress(self) -> Optional[Tuple[int, str]]:
        latest = None
        while not self._progress_q.empty():
            try:
                latest = self._progress_q.get_nowait()
            except Exception:
                break
        return latest

    def try_get_result(self) -> Optional[Tuple[NestResult, Optional[Job]]]:
        """Non-blocking check for worker result (prevents pipe-buffer deadlock on large jobs)."""
        try:
            res, job_dict = self._result_q.get_nowait()
        except Exception:
            return None
        self._proc.join(timeout=2.0)
        return res, (Job.from_dict(job_dict) if job_dict is not None else None)

    def get_result(self, timeout: Optional[float] = None) -> Tuple[NestResult, Optional[Job]]:
        res, job_dict = self._result_q.get(timeout=timeout)
        self._proc.join(timeout=2.0)
        return res, (Job.from_dict(job_dict) if job_dict is not None else None)

    def join(self, timeout: Optional[float] = None) -> None:
        self._proc.join(timeout=timeout)

