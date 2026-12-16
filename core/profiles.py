"""User-editable JSON machine profile loader/saver."""

from __future__ import annotations

import json
import os
from pathlib import Path

from core.models import MachineProfile


def load_machine_profile(path: str | Path) -> MachineProfile:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return MachineProfile.from_dict(data)


def save_machine_profile(profile: MachineProfile, path: str | Path) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(json.dumps(profile.to_dict(), indent=2), encoding="utf-8")
    os.replace(tmp, target)
    return target

