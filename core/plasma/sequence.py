"""Cut sequencing: part-by-part, internal contours before external (small before large), optional heat spread, manual reorder."""

from __future__ import annotations

import math
from typing import List, Tuple

from core.models import Contour, ContourRole, CutOp, CutOpType, Job, PartInstance, new_id


def _contour_center_and_size(c: Contour) -> Tuple[float, float, float]:
    bx0, by0, bx1, by1 = c.bbox()
    cx = (bx0 + bx1) * 0.5
    cy = (by0 + by1) * 0.5
    size = max(0.0, (bx1 - bx0) * (by1 - by0))
    return cx, cy, size


def _instance_center_and_size(inst: PartInstance) -> Tuple[float, float, float]:
    contours = inst.kerf_contours if inst.kerf_contours else inst.contours
    if not contours:
        return (inst.transform.x, inst.transform.y, 0.0)
    xs, ys = [], []
    for c in contours:
        bx0, by0, bx1, by1 = c.bbox()
        xs.extend([bx0, bx1])
        ys.extend([by0, by1])
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    return ((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, max(0.0, (max_x - min_x) * (max_y - min_y)))


def order_instance_contours_for_cutting(inst: PartInstance, contours: List[Contour]) -> List[Contour]:
    """Return `contours` ordered for cutting: ALL INTERNAL holes first (small->large), then EXTERNAL contour(s)."""
    seq_by_cid = {op.contour_id: op.sequence_number for op in inst.cut_ops}

    def _key(c: Contour):
        is_ext = 1 if c.role == ContourRole.EXTERNAL else 0
        cx, cy, size = _contour_center_and_size(c)
        # Always guarantee INTERNAL (0) strictly precedes EXTERNAL (1)
        return (is_ext, seq_by_cid.get(c.id, 10**9), size, cx, cy, c.id)

    return sorted(contours, key=_key)


def build_sheet_sequence(
    job: Job,
    sheet_id: str,
    heat_spread: bool = False,
) -> List[CutOp]:
    """Generate ordered CutOps for all instances on `sheet_id`.

    Part-by-part rule:
    - For Part 1: cut all INTERNAL contours first (small -> large), then Part 1's EXTERNAL contour.
    - Then move to Part 2: cut all INTERNAL contours first (small -> large), then Part 2's EXTERNAL contour.
    - With heat_spread=True: picks the spatially farthest next part to spread thermal load, while still
      cutting each part's internal holes before its own external contour.
    Sequence numbers live strictly on CutOp.sequence_number (never on layers).
    """
    insts = job.instances_on_sheet(sheet_id)
    for inst in insts:
        inst.cut_ops.clear()

    part_entries: List[Tuple[PartInstance, float, float, float, List[Contour]]] = []
    for inst in insts:
        contours = list(inst.kerf_contours if inst.kerf_contours else inst.contours)
        if not contours:
            continue
        cx, cy, size = _instance_center_and_size(inst)
        # Order this part's contours: INTERNAL (0) before EXTERNAL (1), small before large
        contours.sort(
            key=lambda c: (
                1 if c.role == ContourRole.EXTERNAL else 0,
                _contour_center_and_size(c)[2],
                _contour_center_and_size(c)[0],
                _contour_center_and_size(c)[1],
                c.id,
            )
        )
        part_entries.append((inst, cx, cy, size, contours))

    if not part_entries:
        return []

    if not heat_spread:
        # Deterministic left-to-right, bottom-to-top part progression (Part 1 -> Part 2 -> ...)
        part_entries.sort(key=lambda e: (e[1], e[2], e[0].id))
        ordered_parts = part_entries
    else:
        # Alternate spatially distant parts to spread heat, while finishing each part inner->outer
        pool = sorted(part_entries, key=lambda e: (e[1], e[2], e[0].id))
        ordered_parts = [pool.pop(0)]
        while pool:
            lx, ly = ordered_parts[-1][1], ordered_parts[-1][2]
            best_idx = max(range(len(pool)), key=lambda i: math.hypot(pool[i][1] - lx, pool[i][2] - ly))
            ordered_parts.append(pool.pop(best_idx))

    all_ops: List[CutOp] = []
    seq_num = 1
    for inst, _cx, _cy, _size, contours in ordered_parts:
        for c in contours:
            op = CutOp(
                id=new_id(),
                instance_id=inst.id,
                contour_id=c.id,
                sequence_number=seq_num,
                op_type=CutOpType.CUT,
            )
            inst.cut_ops.append(op)
            all_ops.append(op)
            seq_num += 1

    return all_ops


def reorder_sheet_cut_ops(job: Job, sheet_id: str, ordered_op_ids: List[str]) -> List[CutOp]:
    """Manually reorder CutOps on a sheet by their UUIDs."""
    by_id = {}
    for inst in job.instances_on_sheet(sheet_id):
        for op in inst.cut_ops:
            by_id[op.id] = op
    seq = 1
    result: List[CutOp] = []
    seen = set()
    for oid in ordered_op_ids:
        if oid in by_id and oid not in seen:
            by_id[oid].sequence_number = seq
            result.append(by_id[oid])
            seen.add(oid)
            seq += 1
    # Append any unspecified ops at the end
    for oid, op in by_id.items():
        if oid not in seen:
            op.sequence_number = seq
            result.append(op)
            seq += 1
    return result
