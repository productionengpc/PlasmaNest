"""Persistent local Part Library and Batch DXF Import."""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Sequence, Tuple

from core.dxf_io.importer import import_dxf
from core.models import Job, SourcePart
from core.parts import add_part_to_job


@dataclass
class BatchImportEntry:
    path: str
    success: bool
    part_id: str = ""
    part_name: str = ""
    status: str = ""
    error: str = ""


def batch_import_dxf(
    job: Job,
    paths: Sequence[str | Path],
    fallback_unit: str = "mm",
    default_quantity: int = 1,
) -> List[BatchImportEntry]:
    """Import multiple DXF files into `job` without crashing if any individual file is malformed."""
    results: List[BatchImportEntry] = []
    for p in paths:
        fp = Path(p)
        try:
            part = import_dxf(fp, fallback_unit=fallback_unit)
            add_part_to_job(job, part, quantity=default_quantity)
            results.append(
                BatchImportEntry(
                    path=str(fp),
                    success=True,
                    part_id=part.id,
                    part_name=part.name,
                    status=part.validation_status,
                )
            )
        except Exception as exc:
            results.append(BatchImportEntry(path=str(fp), success=False, error=str(exc)))
    return results


class PartLibrary:
    """Offline reusable part library storing DXF files + metadata JSON."""

    def __init__(self, library_dir: str | Path):
        self.root = Path(library_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.index_path = self.root / "library_index.json"
        self.dxf_dir = self.root / "dxfs"
        self.dxf_dir.mkdir(parents=True, exist_ok=True)

    def _read_index(self) -> Dict[str, dict]:
        if not self.index_path.exists():
            return {}
        return json.loads(self.index_path.read_text(encoding="utf-8"))

    def _write_index(self, data: Dict[str, dict]) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, self.index_path)

    def save_part(self, part: SourcePart) -> str:
        idx = self._read_index()
        stored_dxf = ""
        if part.source_file and Path(part.source_file).is_file():
            dst = self.dxf_dir / f"{part.id}_{Path(part.source_file).name}"
            shutil.copy2(part.source_file, dst)
            stored_dxf = str(dst)
        idx[part.id] = {
            "id": part.id,
            "name": part.name,
            "material": part.material,
            "thickness": part.thickness,
            "allowed_rotations": list(part.allowed_rotations),
            "mirror_allowed": part.mirror_allowed,
            "stored_dxf": stored_dxf,
            "part_data": part.to_dict(),
        }
        self._write_index(idx)
        return part.id

    def list_parts(self) -> List[dict]:
        return list(self._read_index().values())

    def load_part(self, part_id: str) -> SourcePart:
        idx = self._read_index()
        entry = idx[part_id]
        part = SourcePart.from_dict(entry["part_data"])
        if entry.get("stored_dxf") and Path(entry["stored_dxf"]).is_file():
            part.source_file = entry["stored_dxf"]
        return part

    def remove_part(self, part_id: str) -> None:
        idx = self._read_index()
        idx.pop(part_id, None)
        self._write_index(idx)

