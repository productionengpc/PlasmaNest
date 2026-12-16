"""Atomic .nestjob zip persistence (job JSON + embedded source DXFs), revision history, and recent files."""

from __future__ import annotations

import copy
import datetime
import json
import os
import zipfile
from pathlib import Path
from typing import List, Optional

from core.layers import sanitize_job_layer_names
from core.models import Job, new_id


def save_job_atomic(
    job: Job,
    path: str | Path,
    revision_note: str = "Saved job",
) -> Path:
    """Save a Job as a self-contained .nestjob zip archive using atomic temp-file + os.replace."""
    target = Path(path)
    if target.suffix.lower() != ".nestjob":
        target = target.with_suffix(".nestjob")
    target.parent.mkdir(parents=True, exist_ok=True)

    job.revision_history.append(
        {
            "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
            "note": revision_note,
            "parts": len(job.parts),
            "instances": len(job.instances),
            "sheets": len(job.sheets),
        }
    )

    tmp_path = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("job.json", json.dumps(job.to_dict(), indent=2))
            for pid, part in job.parts.items():
                if part.source_file and Path(part.source_file).is_file():
                    arc_name = f"sources/{pid}_{Path(part.source_file).name}"
                    zf.write(part.source_file, arcname=arc_name)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise

    job.file_path = str(target)
    return target


def load_job(path: str | Path, extract_sources_dir: Optional[str | Path] = None) -> Job:
    """Load a Job from a .nestjob archive."""
    src = Path(path)
    with zipfile.ZipFile(src, "r") as zf:
        data = json.loads(zf.read("job.json").decode("utf-8"))
        job = Job.from_dict(data)
        sanitize_job_layer_names(job)
        job.file_path = str(src)

        if extract_sources_dir is not None:
            ex_dir = Path(extract_sources_dir)
            ex_dir.mkdir(parents=True, exist_ok=True)
            for member in zf.namelist():
                if member.startswith("sources/") and not member.endswith("/"):
                    fname = Path(member).name
                    out_p = ex_dir / fname
                    out_p.write_bytes(zf.read(member))
                    # Re-link source_file if matching part id prefix
                    for pid, part in job.parts.items():
                        if fname.startswith(f"{pid}_"):
                            part.source_file = str(out_p)
    return job


def duplicate_job(job: Job, new_name: Optional[str] = None) -> Job:
    dup = copy.deepcopy(job)
    dup.id = new_id()
    dup.name = new_name or f"{job.name}_copy"
    dup.file_path = None
    return dup


class RecentFilesManager:
    def __init__(self, config_path: str | Path, max_items: int = 10):
        self.path = Path(config_path)
        self.max_items = max_items

    def list_recent(self) -> List[str]:
        if not self.path.exists():
            return []
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return [p for p in data.get("recent", []) if isinstance(p, str)]
        except Exception:
            return []

    def add(self, file_path: str | Path) -> List[str]:
        fp = str(Path(file_path).resolve())
        items = [p for p in self.list_recent() if p != fp]
        items.insert(0, fp)
        items = items[: self.max_items]
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"recent": items}, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        return items

