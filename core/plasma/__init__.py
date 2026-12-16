"""Plasma preparation pipeline: kerf, small features, leads, cut sequence, and Stage 6 advanced ops."""

from __future__ import annotations

from typing import List, Tuple

from core.models import CutOp, Job, ValidationIssue
from core.plasma.advanced import (
    apply_common_line_cutting,
    apply_microjoints,
    check_skeleton_stability,
)
from core.plasma.features import check_small_features
from core.plasma.kerf import compute_kerf_contours_for_instance
from core.plasma.leads import generate_leads_for_instance
from core.plasma.sequence import build_sheet_sequence, reorder_sheet_cut_ops


def prepare_instance_plasma(job: Job, instance_id: str) -> List[ValidationIssue]:
    """Regenerate kerf, small-feature flags, microjoints, and leads for ONE instance only."""
    inst = job.instances[instance_id]
    part = job.parts[inst.source_part_id]
    profile = job.machine_profile

    issues: List[ValidationIssue] = []
    issues.extend(check_small_features(inst, profile))

    kerf_contours, kerf_errors = compute_kerf_contours_for_instance(part, inst, profile)
    inst.kerf_contours = kerf_contours
    inst.kerf_errors = kerf_errors
    issues.extend(kerf_errors)

    generate_leads_for_instance(job, inst, profile)

    if job.nesting_settings.enable_microjoints:
        apply_microjoints(
            inst,
            count=job.nesting_settings.microjoint_count,
            length=job.nesting_settings.microjoint_length,
        )
    else:
        inst.microjoints.clear()

    return issues


def prepare_job_plasma(job: Job) -> Tuple[List[ValidationIssue], List[CutOp]]:
    """Run plasma preparation across all placed instances in two passes so every lead sees final kerf contours of neighbors."""
    all_issues: List[ValidationIssue] = []
    all_ops: List[CutOp] = []
    profile = job.machine_profile

    # Pass 1: small-feature checks + kerf compensation for ALL instances first (clear old leads)
    for inst in job.instances.values():
        part = job.parts[inst.source_part_id]
        all_issues.extend(check_small_features(inst, profile))
        kerf_contours, kerf_errors = compute_kerf_contours_for_instance(part, inst, profile)
        inst.kerf_contours = kerf_contours
        inst.kerf_errors = kerf_errors
        inst.leads.clear()
        all_issues.extend(kerf_errors)

    # Pass 2: generate collision-free leads seeing ALL neighbors' final kerf contours
    for inst in job.instances.values():
        generate_leads_for_instance(job, inst, profile)
        if job.nesting_settings.enable_microjoints:
            apply_microjoints(
                inst,
                count=job.nesting_settings.microjoint_count,
                length=job.nesting_settings.microjoint_length,
            )
        else:
            inst.microjoints.clear()

    # Pass 3: build cut sequences, common-line, and skeleton stability per sheet
    for sheet in job.sheets:
        ops = build_sheet_sequence(
            job,
            sheet.id,
            heat_spread=job.nesting_settings.enable_heat_spread,
        )
        if job.nesting_settings.enable_common_line:
            apply_common_line_cutting(job, sheet.id)
        all_issues.extend(check_skeleton_stability(job, sheet.id))
        all_ops.extend(ops)
    return all_issues, all_ops


__all__ = [
    "apply_common_line_cutting",
    "apply_microjoints",
    "build_sheet_sequence",
    "check_skeleton_stability",
    "check_small_features",
    "compute_kerf_contours_for_instance",
    "generate_leads_for_instance",
    "prepare_instance_plasma",
    "prepare_job_plasma",
    "reorder_sheet_cut_ops",
]
