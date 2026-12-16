"""Stage 5 (Test H): .nestjob save/load, atomic saves, crash recovery after forced kill, part library, batch import."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from app.jobs import (
    PartLibrary,
    RecentFilesManager,
    RecoveryManager,
    batch_import_dxf,
    duplicate_job,
    load_job,
    save_job_atomic,
)
from core.dxf_io.importer import import_dxf
from core.models import Job, MachineProfile, Sheet
from core.nesting import nest_job
from core.parts import add_part_to_job
from core.plasma import prepare_job_plasma
from tests.fixtures.make_fixtures import make_all_fixtures


@pytest.fixture(scope="module")
def dxf_fixtures(tmp_path_factory) -> dict[str, Path]:
    return make_all_fixtures(tmp_path_factory.mktemp("dxf_stage5_h"))


def test_h_nestjob_save_load_roundtrip_and_recent_files(dxf_fixtures, tmp_path):
    job = Job(
        name="ShopOrder42",
        sheets=[Sheet(index=1, width=600.0, height=400.0, edge_margin=15.0)],
        machine_profile=MachineProfile(kerf_width=1.2),
    )
    add_part_to_job(job, import_dxf(dxf_fixtures["rect_with_holes"], part_name="Plate"), quantity=2)
    assert nest_job(job).success
    prepare_job_plasma(job)

    job_path = tmp_path / "order42.nestjob"
    saved = save_job_atomic(job, job_path, revision_note="Initial nest")
    assert saved.exists()
    assert len(job.revision_history) == 1

    loaded = load_job(saved, extract_sources_dir=tmp_path / "extracted")
    assert loaded.name == "ShopOrder42"
    assert len(loaded.parts) == 1
    assert len(loaded.instances) == 2
    assert len(loaded.layers) == 2
    assert len(loaded.revision_history) == 1
    # Verify leads and kerf contours round-tripped
    for iid, inst in loaded.instances.items():
        assert len(inst.kerf_contours) == len(job.instances[iid].kerf_contours)
        assert len(inst.leads) == len(job.instances[iid].leads)

    # Duplicate job creates independent UUID
    dup = duplicate_job(loaded)
    assert dup.id != loaded.id

    # Recent files
    recent = RecentFilesManager(tmp_path / "recent.json")
    recent.add(saved)
    assert str(saved.resolve()) in recent.list_recent()


def test_h_crash_recovery_after_forced_kill(dxf_fixtures, tmp_path):
    """Spawn a real child process that starts a session, writes an autosave, and terminates via os._exit(9)."""
    recovery_dir = tmp_path / "recovery_state"
    dxf_file = dxf_fixtures["rect_100x50"]

    child_code = f"""
import os
from app.jobs import RecoveryManager
from core.dxf_io.importer import import_dxf
from core.models import Job
from core.parts import add_part_to_job

rm = RecoveryManager(r"{recovery_dir}")
rm.start_session()
job = Job(name="CrashJob")
add_part_to_job(job, import_dxf(r"{dxf_file}", part_name="Bracket"), quantity=3)
rm.write_autosave(job)
os._exit(9)
"""
    proc = subprocess.run([sys.executable, "-c", child_code], check=False)
    assert proc.returncode == 9

    # New process detects crash and recovers the job completely
    rm = RecoveryManager(recovery_dir)
    assert rm.needs_recovery() is True
    recovered = rm.recover_job()
    assert recovered is not None
    assert recovered.name == "CrashJob"
    assert len(recovered.instances) == 3
    assert len(recovered.layers) == 3

    # Pre-op backup & error log
    bpath = rm.create_backup(recovered, "nest")
    assert bpath.exists()
    rm.log_error("test", "Simulated error")
    assert rm.error_log_file.exists()

    # Clean exit removes lock and autosave
    rm.end_session_cleanly()
    assert rm.needs_recovery() is False


def test_h_part_library_and_batch_import(dxf_fixtures, tmp_path):
    job = Job(name="BatchJob")
    paths = [
        dxf_fixtures["rect_100x50"],
        dxf_fixtures["circle_50"],
        dxf_fixtures["broken_open_contour"],
        tmp_path / "nonexistent_file.dxf",
    ]
    entries = batch_import_dxf(job, paths, default_quantity=2)
    assert len(entries) == 4
    assert sum(1 for e in entries if e.success) == 3
    assert entries[3].success is False
    assert len(job.parts) == 3
    assert len(job.instances) == 6

    lib = PartLibrary(tmp_path / "library")
    first_part = next(iter(job.parts.values()))
    first_part.material = "Mild Steel"
    first_part.thickness = 6.0
    lib.save_part(first_part)
    assert len(lib.list_parts()) == 1
    reloaded = lib.load_part(first_part.id)
    assert reloaded.name == first_part.name
    assert reloaded.material == "Mild Steel"
    assert reloaded.thickness == 6.0

