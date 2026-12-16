"""Part management and quantity-to-instances lifecycle."""

from __future__ import annotations

import copy
from typing import List, Optional

from core.geometry import Transform2D
from core.layers import (
    delete_instance,
    format_instance_layer_name,
    pick_layer_color,
    resolve_unique_part_prefixes,
)
from core.models import Job, LayerInfo, PartInstance, SourcePart, new_id


def _create_instance_for_part(
    job: Job,
    part: SourcePart,
    instance_number: int,
    layer_prefix: str,
    sheet_id: Optional[str] = None,
) -> PartInstance:
    inst_id = new_id()
    layer_id = new_id()
    layer_name = format_instance_layer_name(layer_prefix, instance_number)
    tf = Transform2D(0.0, 0.0, 0.0, False)
    inst_contours = [c.transformed(tf, new_instance_id=inst_id, preserve_id=False) for c in part.contours]

    layer = LayerInfo(
        id=layer_id,
        instance_id=inst_id,
        name=layer_name,
        color_rgb=pick_layer_color(len(job.layers)),
        visible=True,
        locked=False,
    )
    inst = PartInstance(
        id=inst_id,
        source_part_id=part.id,
        instance_number=instance_number,
        transform=tf,
        sheet_id=sheet_id,
        locked=False,
        layer_id=layer_id,
        contours=inst_contours,
    )
    job.layers[layer_id] = layer
    job.instances[inst_id] = inst
    return inst


def refresh_instance_layer_names(job: Job) -> None:
    """Recompute default layer names for all parts so sanitized name collisions get -2, -3 suffixes."""
    prefixes = resolve_unique_part_prefixes({pid: p.name for pid, p in job.parts.items()})
    for inst in job.instances.values():
        prefix = prefixes.get(inst.source_part_id)
        layer = job.layers.get(inst.layer_id)
        if prefix and layer:
            layer.name = format_instance_layer_name(prefix, inst.instance_number)


def sync_part_instances(job: Job, part_id: str) -> List[PartInstance]:
    """Ensure the job holds exactly part.quantity independent PartInstance objects for part_id."""
    part = job.parts[part_id]
    prefixes = resolve_unique_part_prefixes({pid: p.name for pid, p in job.parts.items()})
    prefix = prefixes[part_id]

    existing = sorted(
        [inst for inst in job.instances.values() if inst.source_part_id == part_id],
        key=lambda i: i.instance_number,
    )

    target_qty = max(0, int(part.quantity))
    if len(existing) < target_qty:
        next_num = (existing[-1].instance_number + 1) if existing else 1
        for _ in range(target_qty - len(existing)):
            inst = _create_instance_for_part(job, part, next_num, prefix)
            existing.append(inst)
            next_num += 1
    elif len(existing) > target_qty:
        to_remove = existing[target_qty:]
        for inst in to_remove:
            delete_instance(job, inst.id)
        existing = existing[:target_qty]

    return existing


def add_part_to_job(job: Job, part: SourcePart, quantity: Optional[int] = None) -> List[PartInstance]:
    if quantity is not None:
        part.quantity = max(0, int(quantity))
    job.parts[part.id] = part
    refresh_instance_layer_names(job)
    return sync_part_instances(job, part.id)


def update_part_quantity(job: Job, part_id: str, quantity: int) -> List[PartInstance]:
    job.parts[part_id].quantity = max(0, int(quantity))
    return sync_part_instances(job, part_id)


def rename_part(job: Job, part_id: str, new_name: str) -> None:
    job.parts[part_id].name = new_name.strip() or "PART"
    refresh_instance_layer_names(job)


def remove_part(job: Job, part_id: str) -> None:
    inst_ids = [inst.id for inst in job.instances.values() if inst.source_part_id == part_id]
    for iid in inst_ids:
        delete_instance(job, iid)
    job.parts.pop(part_id, None)
    refresh_instance_layer_names(job)


def duplicate_part(job: Job, part_id: str) -> SourcePart:
    orig = job.parts[part_id]
    dup = copy.deepcopy(orig)
    dup.id = new_id()
    dup.name = f"{orig.name}_copy"
    for c in dup.contours:
        c.id = new_id()
    add_part_to_job(job, dup)
    return dup


def replace_part_source(job: Job, part_id: str, new_source: SourcePart) -> None:
    """Replace geometry of an existing part while preserving part UUID, metadata, and instance UUIDs."""
    old = job.parts[part_id]
    old.source_file = new_source.source_file
    old.unit_source = new_source.unit_source
    old.unit_was_missing = new_source.unit_was_missing
    old.contours = new_source.contours
    old.untouched_contours = new_source.untouched_contours
    old.bbox = new_source.bbox
    old.net_area = new_source.net_area
    old.perimeter = new_source.perimeter
    old.validation_issues = new_source.validation_issues
    old.source_hash = new_source.source_hash
    old.raw_dxf_filename = new_source.raw_dxf_filename
    # Refresh instance contours from new source using each instance's existing transform
    for inst in job.instances.values():
        if inst.source_part_id == part_id:
            inst.contours = [
                c.transformed(inst.transform, new_instance_id=inst.id, preserve_id=False)
                for c in old.contours
            ]
            inst.kerf_contours.clear()
            inst.leads.clear()
            inst.microjoints.clear()
            inst.cut_ops.clear()
            inst.kerf_errors.clear()


def apply_instance_transform(job: Job, instance_id: str, new_transform: Transform2D) -> None:
    """Update an instance's transform and recompute its nesting contours from immutable source."""
    inst = job.instances[instance_id]
    part = job.parts[inst.source_part_id]
    # Compute delta transform to move existing leads/kerf together if present
    old_tf = inst.transform
    inst.transform = new_transform
    # Rebuild nesting contours directly from source (never compounding float drift!)
    old_id_by_src = {c.source_contour_id: c.id for c in inst.contours if c.source_contour_id}
    new_contours = []
    for src_c in part.contours:
        tc = src_c.transformed(new_transform, new_instance_id=inst.id, preserve_id=False)
        if src_c.id in old_id_by_src:
            tc.id = old_id_by_src[src_c.id]
        new_contours.append(tc)
    inst.contours = new_contours

    # Move existing leads and kerf contours rigidly with the instance if they exist
    if inst.leads or inst.kerf_contours:
        # Compute inverse of old_tf composed with new_transform
        # For rigid transform: if p_old = old_tf(p_src), p_new = new_tf(p_src)
        # We can compute relative rigid transform delta such that delta(old_tf(p)) == new_tf(p)
        import math

        if old_tf.mirrored == new_transform.mirrored:
            drot = (new_transform.rotation_deg - old_tf.rotation_deg) % 360.0
            rad = math.radians(drot)
            c, s = math.cos(rad), math.sin(rad)
            dx = new_transform.x - (old_tf.x * c - old_tf.y * s)
            dy = new_transform.y - (old_tf.x * s + old_tf.y * c)
            delta = Transform2D(x=dx, y=dy, rotation_deg=drot, mirrored=False)
            inst.leads = [l.transformed(delta) for l in inst.leads]
            inst.kerf_contours = [kc.transformed(delta, new_instance_id=inst.id, preserve_id=True) for kc in inst.kerf_contours]
        else:
            # Mirroring changed: invalidate kerf/leads so plasma prep regenerates cleanly
            inst.leads.clear()
            inst.kerf_contours.clear()
            inst.microjoints.clear()
            inst.cut_ops.clear()

