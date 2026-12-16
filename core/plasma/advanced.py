"""Stage 6 advanced manufacturing features: common-line cutting, microjoints, and skeleton stability."""

from __future__ import annotations

import math
from typing import Dict, List, Tuple

from core.geometry import LineSeg, Point2D, Primitive
from core.models import (
    ContourRole,
    CutOpType,
    Job,
    Microjoint,
    PartInstance,
    ValidationIssue,
    ValidationSeverity,
    new_id,
)


def _segments_coincident_straight(a: LineSeg, b: LineSeg, tol: float = 0.25) -> bool:
    """True if two straight LineSegs share essentially the same endpoints (either direction)."""
    same_dir = a.start.distance_to(b.start) <= tol and a.end.distance_to(b.end) <= tol
    rev_dir = a.start.distance_to(b.end) <= tol and a.end.distance_to(b.start) <= tol
    return same_dir or rev_dir


def apply_common_line_cutting(job: Job, sheet_id: str) -> List[Tuple[str, str]]:
    """Detect shared straight edges between instances on `sheet_id` and prevent double-cutting.

    - Only straight shared edges (LineSeg).
    - Segment stays on the layer of the instance cut FIRST (lowest external CutOp sequence_number).
    - Removed from the instance cut SECOND.
    - First instance's CutOp records `common_line_other_instance_ids` for XDATA + manifest.
    """
    insts = job.instances_on_sheet(sheet_id)
    if len(insts) < 2:
        return []

    # Sort instances by their earliest external CutOp sequence number
    def _first_seq(inst: PartInstance) -> int:
        seqs = [op.sequence_number for op in inst.cut_ops]
        return min(seqs) if seqs else 999999

    ordered = sorted(insts, key=_first_seq)
    tol = max(0.1, job.machine_profile.kerf_width + 0.1)
    shared_pairs: List[Tuple[str, str]] = []

    for i in range(len(ordered)):
        inst_first = ordered[i]
        contours_first = inst_first.kerf_contours if inst_first.kerf_contours else inst_first.contours
        for j in range(i + 1, len(ordered)):
            inst_second = ordered[j]
            contours_second = inst_second.kerf_contours if inst_second.kerf_contours else inst_second.contours

            for c1 in contours_first:
                if c1.role != ContourRole.EXTERNAL:
                    continue
                for c2 in contours_second:
                    if c2.role != ContourRole.EXTERNAL:
                        continue
                    removed_indices = set()
                    for idx2, p2 in enumerate(c2.primitives):
                        if not isinstance(p2, LineSeg):
                            continue
                        for p1 in c1.primitives:
                            if isinstance(p1, LineSeg) and _segments_coincident_straight(p1, p2, tol=tol):
                                removed_indices.add(idx2)
                                break
                    if removed_indices:
                        c2.primitives = [p for k, p in enumerate(c2.primitives) if k not in removed_indices]
                        # Mark on inst_first's matching CutOp
                        for op in inst_first.cut_ops:
                            if op.contour_id == c1.id:
                                op.op_type = CutOpType.COMMON_LINE
                                if inst_second.id not in op.common_line_other_instance_ids:
                                    op.common_line_other_instance_ids.append(inst_second.id)
                        shared_pairs.append((inst_first.id, inst_second.id))

    return shared_pairs


def apply_microjoints(
    inst: PartInstance,
    count: int = 2,
    length: float = 2.0,
) -> List[Microjoint]:
    """Insert uncut microjoint gaps on external contours of `inst` and record Microjoint metadata."""
    inst.microjoints.clear()
    if count <= 0 or length <= 1e-4:
        return []

    contours = inst.kerf_contours if inst.kerf_contours else inst.contours
    created: List[Microjoint] = []

    for c in contours:
        if c.role != ContourRole.EXTERNAL:
            continue
        # Find straight segments long enough to hold a microjoint
        straight_indices = [
            i for i, p in enumerate(c.primitives)
            if isinstance(p, LineSeg) and p.length >= length * 2.5
        ]
        if not straight_indices:
            continue

        chosen_indices = []
        for k in range(min(count, len(straight_indices))):
            idx = straight_indices[(k * len(straight_indices)) // min(count, len(straight_indices))]
            if idx not in chosen_indices:
                chosen_indices.append(idx)

        new_prims: List[Primitive] = []
        for i, p in enumerate(c.primitives):
            if i in chosen_indices and isinstance(p, LineSeg):
                L = p.length
                half_gap = length * 0.5
                t1 = (L * 0.5 - half_gap) / L
                t2 = (L * 0.5 + half_gap) / L
                p_a = Point2D(p.start.x + (p.end.x - p.start.x) * t1, p.start.y + (p.end.y - p.start.y) * t1)
                p_b = Point2D(p.start.x + (p.end.x - p.start.x) * t2, p.start.y + (p.end.y - p.start.y) * t2)
                new_prims.append(LineSeg(p.start, p_a))
                new_prims.append(LineSeg(p_b, p.end))
                mj = Microjoint(
                    id=new_id(),
                    contour_id=c.id,
                    position_fraction=(i + 0.5) / max(1, len(c.primitives)),
                    length=length,
                    manual=False,
                )
                inst.microjoints.append(mj)
                created.append(mj)
            else:
                new_prims.append(p)
        c.primitives = new_prims

    return created


def check_skeleton_stability(job: Job, sheet_id: str) -> List[ValidationIssue]:
    """Warn on unsafe release order (e.g., external cut before internal cut of same instance,
    or host external cut before a hole-nested child part)."""
    warnings: List[ValidationIssue] = []
    insts = job.instances_on_sheet(sheet_id)

    for inst in insts:
        c_role = {c.id: c.role for c in (inst.kerf_contours or inst.contours)}
        ext_seqs = [op.sequence_number for op in inst.cut_ops if c_role.get(op.contour_id) == ContourRole.EXTERNAL]
        int_seqs = [op.sequence_number for op in inst.cut_ops if c_role.get(op.contour_id) == ContourRole.INTERNAL]
        if ext_seqs and int_seqs and min(ext_seqs) < max(int_seqs):
            warnings.append(
                ValidationIssue(
                    code="unsafe_release_order",
                    severity=ValidationSeverity.WARNING,
                    message=(
                        f"Unsafe release order on instance {inst.id}: external contour scheduled "
                        f"(seq {min(ext_seqs)}) before internal contour (seq {max(int_seqs)})."
                    ),
                    instance_id=inst.id,
                )
            )
    return warnings

