"""Per-instance layer naming contract and layer operations by instance UUID."""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from core.models import Job, LayerInfo, PartInstance

# Global layers use a leading underscore and NEVER hold profile or lead geometry.
GLOBAL_LAYERS = (
    "_SHEET",
    "_MARGIN",
    "_KEEPOUT",
    "_DEFECT",
    "_LABELS",
    "_MARKING",
    "_DIMS",
    "_RAPIDS",
)

# Forbidden DXF/AutoCAD symbol characters (including '^' DXF control escape, ',' layer filter delimiter,
# whitespace, control chars, and non-ASCII) replaced by "_"
_FORBIDDEN_RE = re.compile(r'[\s<>/\\":;?\*\|=`,\^]|[^\x21-\x7e]')

# Distinct engineering palette (RGB) for auto-assigning layer colors
_PALETTE: List[Tuple[int, int, int]] = [
    (0, 180, 255),
    (80, 220, 100),
    (255, 180, 40),
    (220, 100, 255),
    (255, 100, 120),
    (60, 220, 200),
    (255, 230, 80),
    (140, 160, 255),
    (255, 140, 80),
    (180, 240, 80),
]


def sanitize_part_name(name: str) -> str:
    """Replace spaces, '^', ',', < > / \\ \" : ; ? * | = `, and non-ASCII/control chars with '_'."""
    sanitized = _FORBIDDEN_RE.sub("_", name.strip())
    if not sanitized:
        sanitized = "PART"
    # Prevent accidental collision with global "_" prefix
    if sanitized.startswith("_"):
        sanitized = "P" + sanitized
    # Keep safely within AutoCAD's 255-char extended symbol table limit
    if len(sanitized) > 200:
        sanitized = sanitized[:200]
    return sanitized


def sanitize_job_layer_names(job: Job) -> None:
    """Ensure every per-instance layer name in `job` is AutoCAD-safe and unique."""
    used = set(GLOBAL_LAYERS) | {"0", "Defpoints"}
    for layer in job.layers.values():
        if is_global_layer(layer.name):
            continue
        clean = sanitize_part_name(layer.name)
        candidate = clean
        suffix = 2
        while candidate in used:
            candidate = f"{clean}-{suffix}"
            suffix += 1
        layer.name = candidate
        used.add(candidate)


def resolve_unique_part_prefixes(part_id_to_name: Dict[str, str]) -> Dict[str, str]:
    """Compute unique sanitized prefixes for all parts in a job.
    If two parts collide after sanitizing, suffix '-2', '-3', ...
    """
    counts: Dict[str, int] = {}
    result: Dict[str, str] = {}
    for part_id, raw_name in part_id_to_name.items():
        base = sanitize_part_name(raw_name)
        n = counts.get(base, 0) + 1
        counts[base] = n
        result[part_id] = base if n == 1 else f"{base}-{n}"
    return result


def format_instance_layer_name(sanitized_prefix: str, instance_number: int) -> str:
    """Format {PARTNAME}_{NNN}: 3-digit zero-padded (4+ digits above 999)."""
    if instance_number < 1:
        raise ValueError(f"instance_number must be >= 1, got {instance_number}")
    width = 3 if instance_number <= 999 else len(str(instance_number))
    return f"{sanitized_prefix}_{instance_number:0{width}d}"


def pick_layer_color(index: int) -> Tuple[int, int, int]:
    return _PALETTE[index % len(_PALETTE)]


def is_global_layer(layer_name: str) -> bool:
    return layer_name.startswith("_")


# --- Layer operations acting on the whole instance through its ID ---

def set_instance_visibility(job: Job, instance_id: str, visible: bool) -> None:
    layer = job.get_layer_for_instance(instance_id)
    if layer is not None:
        layer.visible = visible


def set_instance_locked(job: Job, instance_id: str, locked: bool) -> None:
    inst = job.instances.get(instance_id)
    layer = job.get_layer_for_instance(instance_id)
    if inst is not None:
        inst.locked = locked
    if layer is not None:
        layer.locked = locked


def isolate_instance(job: Job, instance_id: str) -> None:
    """Show only the target instance's layer and hide all other instance layers."""
    for inst_id, inst in job.instances.items():
        layer = job.layers.get(inst.layer_id)
        if layer is not None:
            layer.visible = (inst_id == instance_id)


def show_all_instances(job: Job) -> None:
    for layer in job.layers.values():
        layer.visible = True


def rename_instance_layer(job: Job, instance_id: str, new_name: str) -> str:
    """Rename an instance's layer without changing its UUID identity."""
    layer = job.get_layer_for_instance(instance_id)
    if layer is None:
        raise KeyError(f"Instance not found: {instance_id}")
    cleaned = sanitize_part_name(new_name)
    # Ensure uniqueness across existing layers
    existing = {l.name for lid, l in job.layers.items() if lid != layer.id}
    final_name = cleaned
    suffix = 2
    while final_name in existing:
        final_name = f"{cleaned}-{suffix}"
        suffix += 1
    layer.name = final_name
    return final_name


def set_instance_color(job: Job, instance_id: str, rgb: Tuple[int, int, int]) -> None:
    layer = job.get_layer_for_instance(instance_id)
    if layer is not None:
        layer.color_rgb = rgb


def delete_instance(job: Job, instance_id: str) -> Optional[PartInstance]:
    """Deleting an instance deletes its layer and every entity linked to it."""
    inst = job.instances.pop(instance_id, None)
    if inst is None:
        return None
    job.layers.pop(inst.layer_id, None)
    # Also clean up any common-line references from other instances
    for other in job.instances.values():
        for op in other.cut_ops:
            if instance_id in op.common_line_other_instance_ids:
                op.common_line_other_instance_ids = [
                    x for x in op.common_line_other_instance_ids if x != instance_id
                ]
    return inst


def instance_entity_count(inst: PartInstance) -> int:
    """Count total geometric entities belonging to this instance (profile + leads)."""
    source_contours = inst.kerf_contours if inst.kerf_contours else inst.contours
    profile_count = sum(len(c.primitives) for c in source_contours)
    lead_count = sum(len(l.primitives) for l in inst.leads)
    return profile_count + lead_count

