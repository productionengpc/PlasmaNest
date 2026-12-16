"""Job persistence, autosave, crash recovery, part library, and batch import."""

from app.jobs.library import BatchImportEntry, PartLibrary, batch_import_dxf
from app.jobs.recovery import RecoveryManager
from app.jobs.storage import RecentFilesManager, duplicate_job, load_job, save_job_atomic

__all__ = [
    "BatchImportEntry",
    "PartLibrary",
    "RecentFilesManager",
    "RecoveryManager",
    "batch_import_dxf",
    "duplicate_job",
    "load_job",
    "save_job_atomic",
]

