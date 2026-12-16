"""Irregular-shape nesting engine and multiprocessing worker."""

from core.nesting.engine import (
    NestResult,
    instance_exact_polygon,
    nest_job,
    part_outer_polygon,
    sheet_usable_polygon,
    validate_sheet_placements,
)
from core.nesting.worker import NestingWorker

__all__ = [
    "NestResult",
    "NestingWorker",
    "instance_exact_polygon",
    "nest_job",
    "part_outer_polygon",
    "sheet_usable_polygon",
    "validate_sheet_placements",
]

