"""Core domain data model with stable UUIDs and three-state geometry separation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple

from core.geometry import (
    Point2D,
    Primitive,
    Transform2D,
    primitive_from_dict,
    primitives_bbox,
    primitives_hash,
)


def new_id() -> str:
    return str(uuid.uuid4())


class ContourRole(str, Enum):
    EXTERNAL = "external"
    INTERNAL = "internal"


class LeadKind(str, Enum):
    IN = "in"
    OUT = "out"


class LeadStyle(str, Enum):
    STRAIGHT = "straight"
    ARC = "arc"


class GeometryState(str, Enum):
    SOURCE = "source"
    NESTING = "nesting"
    CUTTING = "cutting"


class ValidationSeverity(str, Enum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class CutOpType(str, Enum):
    CUT = "cut"
    MARKING = "marking"
    COMMON_LINE = "common_line"


@dataclass
class ValidationIssue:
    code: str
    severity: ValidationSeverity
    message: str
    count: int = 1
    contour_id: Optional[str] = None
    instance_id: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity.value,
            "message": self.message,
            "count": self.count,
            "contour_id": self.contour_id,
            "instance_id": self.instance_id,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ValidationIssue":
        return cls(
            code=d["code"],
            severity=ValidationSeverity(d["severity"]),
            message=d["message"],
            count=int(d.get("count", 1)),
            contour_id=d.get("contour_id"),
            instance_id=d.get("instance_id"),
        )


@dataclass
class RepairRecord:
    action: str
    timestamp: str
    before_summary: str
    after_summary: str

    def to_dict(self) -> dict:
        return {
            "action": self.action,
            "timestamp": self.timestamp,
            "before_summary": self.before_summary,
            "after_summary": self.after_summary,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "RepairRecord":
        return cls(**d)


@dataclass
class LeadSettings:
    enabled: bool = True
    style: LeadStyle = LeadStyle.ARC
    length: float = 6.0
    angle_deg: float = 45.0
    radius: float = 4.0

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "style": self.style.value,
            "length": self.length,
            "angle_deg": self.angle_deg,
            "radius": self.radius,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LeadSettings":
        return cls(
            enabled=bool(d.get("enabled", True)),
            style=LeadStyle(d.get("style", "arc")),
            length=float(d.get("length", 6.0)),
            angle_deg=float(d.get("angle_deg", 45.0)),
            radius=float(d.get("radius", 4.0)),
        )


@dataclass
class Lead:
    """A lead-in or lead-out linked by UUID to a Contour."""
    id: str = field(default_factory=new_id)
    contour_id: str = ""
    kind: LeadKind = LeadKind.IN
    style: LeadStyle = LeadStyle.ARC
    primitives: List[Primitive] = field(default_factory=list)
    pierce_point: Optional[Point2D] = None
    attach_point: Optional[Point2D] = None
    length: float = 0.0
    angle_deg: float = 0.0
    radius: float = 0.0
    manual_override: bool = False

    def transformed(self, tf: Transform2D) -> "Lead":
        return Lead(
            id=self.id,
            contour_id=self.contour_id,
            kind=self.kind,
            style=self.style,
            primitives=[p.transformed(tf) for p in self.primitives],
            pierce_point=tf.apply_point(self.pierce_point) if self.pierce_point else None,
            attach_point=tf.apply_point(self.attach_point) if self.attach_point else None,
            length=self.length,
            angle_deg=self.angle_deg,
            radius=self.radius,
            manual_override=self.manual_override,
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "contour_id": self.contour_id,
            "kind": self.kind.value,
            "style": self.style.value,
            "primitives": [p.to_dict() for p in self.primitives],
            "pierce_point": [self.pierce_point.x, self.pierce_point.y] if self.pierce_point else None,
            "attach_point": [self.attach_point.x, self.attach_point.y] if self.attach_point else None,
            "length": self.length,
            "angle_deg": self.angle_deg,
            "radius": self.radius,
            "manual_override": self.manual_override,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Lead":
        return cls(
            id=d["id"],
            contour_id=d["contour_id"],
            kind=LeadKind(d["kind"]),
            style=LeadStyle(d["style"]),
            primitives=[primitive_from_dict(p) for p in d.get("primitives", [])],
            pierce_point=Point2D(*d["pierce_point"]) if d.get("pierce_point") else None,
            attach_point=Point2D(*d["attach_point"]) if d.get("attach_point") else None,
            length=float(d.get("length", 0.0)),
            angle_deg=float(d.get("angle_deg", 0.0)),
            radius=float(d.get("radius", 0.0)),
            manual_override=bool(d.get("manual_override", False)),
        )


@dataclass
class Microjoint:
    id: str = field(default_factory=new_id)
    contour_id: str = ""
    position_fraction: float = 0.5  # 0..1 along contour perimeter
    length: float = 2.0
    manual: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "contour_id": self.contour_id,
            "position_fraction": self.position_fraction,
            "length": self.length,
            "manual": self.manual,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Microjoint":
        return cls(**d)


@dataclass
class Contour:
    """A single chained contour (external or internal) linked by UUID."""
    id: str = field(default_factory=new_id)
    instance_id: Optional[str] = None
    source_contour_id: Optional[str] = None
    role: ContourRole = ContourRole.EXTERNAL
    primitives: List[Primitive] = field(default_factory=list)
    closed: bool = True
    containment_depth: int = 0
    functional_edge_indices: List[int] = field(default_factory=list)
    kerf_side_override: Optional[str] = None  # None (auto), "left", "right", "none"
    lead_in_override: Optional[LeadSettings] = None
    lead_out_override: Optional[LeadSettings] = None
    flagged_no_lead: bool = False
    no_lead_reason: str = ""
    small_feature_flags: List[str] = field(default_factory=list)

    @property
    def perimeter(self) -> float:
        return sum(p.length for p in self.primitives)

    def bbox(self) -> Tuple[float, float, float, float]:
        return primitives_bbox(self.primitives)

    def transformed(self, tf: Transform2D, new_instance_id: Optional[str] = None, preserve_id: bool = True) -> "Contour":
        return Contour(
            id=self.id if preserve_id else new_id(),
            instance_id=new_instance_id if new_instance_id is not None else self.instance_id,
            source_contour_id=self.source_contour_id or self.id,
            role=self.role,
            primitives=[p.transformed(tf) for p in self.primitives],
            closed=self.closed,
            containment_depth=self.containment_depth,
            functional_edge_indices=list(self.functional_edge_indices),
            kerf_side_override=self.kerf_side_override,
            lead_in_override=self.lead_in_override,
            lead_out_override=self.lead_out_override,
            flagged_no_lead=self.flagged_no_lead,
            no_lead_reason=self.no_lead_reason,
            small_feature_flags=list(self.small_feature_flags),
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "instance_id": self.instance_id,
            "source_contour_id": self.source_contour_id,
            "role": self.role.value,
            "primitives": [p.to_dict() for p in self.primitives],
            "closed": self.closed,
            "containment_depth": self.containment_depth,
            "functional_edge_indices": list(self.functional_edge_indices),
            "kerf_side_override": self.kerf_side_override,
            "lead_in_override": self.lead_in_override.to_dict() if self.lead_in_override else None,
            "lead_out_override": self.lead_out_override.to_dict() if self.lead_out_override else None,
            "flagged_no_lead": self.flagged_no_lead,
            "no_lead_reason": self.no_lead_reason,
            "small_feature_flags": list(self.small_feature_flags),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Contour":
        return cls(
            id=d["id"],
            instance_id=d.get("instance_id"),
            source_contour_id=d.get("source_contour_id"),
            role=ContourRole(d["role"]),
            primitives=[primitive_from_dict(p) for p in d.get("primitives", [])],
            closed=bool(d.get("closed", True)),
            containment_depth=int(d.get("containment_depth", 0)),
            functional_edge_indices=list(d.get("functional_edge_indices", [])),
            kerf_side_override=d.get("kerf_side_override"),
            lead_in_override=LeadSettings.from_dict(d["lead_in_override"]) if d.get("lead_in_override") else None,
            lead_out_override=LeadSettings.from_dict(d["lead_out_override"]) if d.get("lead_out_override") else None,
            flagged_no_lead=bool(d.get("flagged_no_lead", False)),
            no_lead_reason=d.get("no_lead_reason", ""),
            small_feature_flags=list(d.get("small_feature_flags", [])),
        )


@dataclass
class CutOp:
    """Cutting operation holding sequence order (never stored on layers)."""
    id: str = field(default_factory=new_id)
    instance_id: str = ""
    contour_id: str = ""
    sequence_number: int = 0
    op_type: CutOpType = CutOpType.CUT
    common_line_other_instance_ids: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "instance_id": self.instance_id,
            "contour_id": self.contour_id,
            "sequence_number": self.sequence_number,
            "op_type": self.op_type.value,
            "common_line_other_instance_ids": list(self.common_line_other_instance_ids),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "CutOp":
        return cls(
            id=d["id"],
            instance_id=d["instance_id"],
            contour_id=d["contour_id"],
            sequence_number=int(d.get("sequence_number", 0)),
            op_type=CutOpType(d.get("op_type", "cut")),
            common_line_other_instance_ids=list(d.get("common_line_other_instance_ids", [])),
        )


@dataclass
class SourcePart:
    """Immutable imported source part (GeometryState.SOURCE)."""
    id: str = field(default_factory=new_id)
    name: str = "PART"
    source_file: str = ""
    unit_source: str = "mm"
    unit_was_missing: bool = False
    contours: List[Contour] = field(default_factory=list)
    untouched_contours: List[Contour] = field(default_factory=list)  # preserved copy prior to any user repair
    bbox: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    net_area: float = 0.0
    perimeter: float = 0.0
    validation_issues: List[ValidationIssue] = field(default_factory=list)
    repair_history: List[RepairRecord] = field(default_factory=list)
    quantity: int = 1
    material: str = ""
    thickness: float = 0.0
    allowed_rotations: List[float] = field(default_factory=lambda: [0.0, 90.0, 180.0, 270.0])
    mirror_allowed: bool = False
    grain_direction: Optional[str] = None  # None, "X", "Y"
    part_spacing_override: Optional[float] = None
    lead_in_override: Optional[LeadSettings] = None
    lead_out_override: Optional[LeadSettings] = None
    marking_text: str = ""
    source_hash: str = ""
    raw_dxf_filename: str = ""

    def compute_source_hash(self) -> str:
        all_prims: List[Primitive] = []
        for c in self.contours:
            all_prims.extend(c.primitives)
        return primitives_hash(all_prims)

    @property
    def width(self) -> float:
        return self.bbox[2] - self.bbox[0]

    @property
    def height(self) -> float:
        return self.bbox[3] - self.bbox[1]

    @property
    def validation_status(self) -> str:
        if any(i.severity == ValidationSeverity.ERROR for i in self.validation_issues):
            return "error"
        if any(i.severity == ValidationSeverity.WARNING for i in self.validation_issues):
            return "warning"
        return "valid"

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "source_file": self.source_file,
            "unit_source": self.unit_source,
            "unit_was_missing": self.unit_was_missing,
            "contours": [c.to_dict() for c in self.contours],
            "untouched_contours": [c.to_dict() for c in self.untouched_contours],
            "bbox": list(self.bbox),
            "net_area": self.net_area,
            "perimeter": self.perimeter,
            "validation_issues": [v.to_dict() for v in self.validation_issues],
            "repair_history": [r.to_dict() for r in self.repair_history],
            "quantity": self.quantity,
            "material": self.material,
            "thickness": self.thickness,
            "allowed_rotations": list(self.allowed_rotations),
            "mirror_allowed": self.mirror_allowed,
            "grain_direction": self.grain_direction,
            "part_spacing_override": self.part_spacing_override,
            "lead_in_override": self.lead_in_override.to_dict() if self.lead_in_override else None,
            "lead_out_override": self.lead_out_override.to_dict() if self.lead_out_override else None,
            "marking_text": self.marking_text,
            "source_hash": self.source_hash,
            "raw_dxf_filename": self.raw_dxf_filename,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SourcePart":
        return cls(
            id=d["id"],
            name=d["name"],
            source_file=d.get("source_file", ""),
            unit_source=d.get("unit_source", "mm"),
            unit_was_missing=bool(d.get("unit_was_missing", False)),
            contours=[Contour.from_dict(c) for c in d.get("contours", [])],
            untouched_contours=[Contour.from_dict(c) for c in d.get("untouched_contours", [])],
            bbox=tuple(d.get("bbox", (0.0, 0.0, 0.0, 0.0))),
            net_area=float(d.get("net_area", 0.0)),
            perimeter=float(d.get("perimeter", 0.0)),
            validation_issues=[ValidationIssue.from_dict(v) for v in d.get("validation_issues", [])],
            repair_history=[RepairRecord.from_dict(r) for r in d.get("repair_history", [])],
            quantity=int(d.get("quantity", 1)),
            material=d.get("material", ""),
            thickness=float(d.get("thickness", 0.0)),
            allowed_rotations=[float(a) for a in d.get("allowed_rotations", [0.0, 90.0, 180.0, 270.0])],
            mirror_allowed=bool(d.get("mirror_allowed", False)),
            grain_direction=d.get("grain_direction"),
            part_spacing_override=d.get("part_spacing_override"),
            lead_in_override=LeadSettings.from_dict(d["lead_in_override"]) if d.get("lead_in_override") else None,
            lead_out_override=LeadSettings.from_dict(d["lead_out_override"]) if d.get("lead_out_override") else None,
            marking_text=d.get("marking_text", ""),
            source_hash=d.get("source_hash", ""),
            raw_dxf_filename=d.get("raw_dxf_filename", ""),
        )


@dataclass
class LayerInfo:
    """Per-instance layer metadata linked by instance_id (never by name)."""
    id: str = field(default_factory=new_id)
    instance_id: str = ""
    name: str = ""
    color_rgb: Tuple[int, int, int] = (0, 200, 255)
    visible: bool = True
    locked: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "instance_id": self.instance_id,
            "name": self.name,
            "color_rgb": list(self.color_rgb),
            "visible": self.visible,
            "locked": self.locked,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "LayerInfo":
        return cls(
            id=d["id"],
            instance_id=d["instance_id"],
            name=d["name"],
            color_rgb=tuple(d.get("color_rgb", (0, 200, 255))),
            visible=bool(d.get("visible", True)),
            locked=bool(d.get("locked", False)),
        )


@dataclass
class PartInstance:
    """One physical part instance placed on a sheet, owning its own layer and cutting geometry."""
    id: str = field(default_factory=new_id)
    source_part_id: str = ""
    instance_number: int = 1
    transform: Transform2D = field(default_factory=Transform2D)
    sheet_id: Optional[str] = None
    locked: bool = False
    layer_id: str = field(default_factory=new_id)
    # Instance-level contour copies (nesting state = source + transform; cutting state = kerf_contours + leads)
    contours: List[Contour] = field(default_factory=list)
    kerf_contours: List[Contour] = field(default_factory=list)
    leads: List[Lead] = field(default_factory=list)
    microjoints: List[Microjoint] = field(default_factory=list)
    cut_ops: List[CutOp] = field(default_factory=list)
    kerf_errors: List[ValidationIssue] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_part_id": self.source_part_id,
            "instance_number": self.instance_number,
            "transform": self.transform.to_dict(),
            "sheet_id": self.sheet_id,
            "locked": self.locked,
            "layer_id": self.layer_id,
            "contours": [c.to_dict() for c in self.contours],
            "kerf_contours": [c.to_dict() for c in self.kerf_contours],
            "leads": [l.to_dict() for l in self.leads],
            "microjoints": [m.to_dict() for m in self.microjoints],
            "cut_ops": [o.to_dict() for o in self.cut_ops],
            "kerf_errors": [e.to_dict() for e in self.kerf_errors],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "PartInstance":
        return cls(
            id=d["id"],
            source_part_id=d["source_part_id"],
            instance_number=int(d.get("instance_number", 1)),
            transform=Transform2D.from_dict(d.get("transform", {})),
            sheet_id=d.get("sheet_id"),
            locked=bool(d.get("locked", False)),
            layer_id=d.get("layer_id", new_id()),
            contours=[Contour.from_dict(c) for c in d.get("contours", [])],
            kerf_contours=[Contour.from_dict(c) for c in d.get("kerf_contours", [])],
            leads=[Lead.from_dict(l) for l in d.get("leads", [])],
            microjoints=[Microjoint.from_dict(m) for m in d.get("microjoints", [])],
            cut_ops=[CutOp.from_dict(o) for o in d.get("cut_ops", [])],
            kerf_errors=[ValidationIssue.from_dict(e) for e in d.get("kerf_errors", [])],
        )


@dataclass
class Zone:
    """Keep-out or defect zone on a sheet."""
    id: str = field(default_factory=new_id)
    kind: str = "keepout"  # "keepout" or "defect"
    shape: str = "rect"  # "rect", "circle", "polygon"
    params: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "shape": self.shape, "params": self.params}

    @classmethod
    def from_dict(cls, d: dict) -> "Zone":
        return cls(id=d["id"], kind=d["kind"], shape=d["shape"], params=dict(d.get("params", {})))


@dataclass
class Sheet:
    id: str = field(default_factory=new_id)
    index: int = 1
    width: float = 2500.0
    height: float = 1250.0
    thickness: float = 0.0
    material: str = ""
    edge_margin: float = 10.0
    grain_direction: Optional[str] = None
    is_remnant: bool = False
    remnant_polygon: List[Tuple[float, float]] = field(default_factory=list)
    remnant_source_job: str = ""
    remnant_date: str = ""
    keepout_zones: List[Zone] = field(default_factory=list)
    defect_zones: List[Zone] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "index": self.index,
            "width": self.width,
            "height": self.height,
            "thickness": self.thickness,
            "material": self.material,
            "edge_margin": self.edge_margin,
            "grain_direction": self.grain_direction,
            "is_remnant": self.is_remnant,
            "remnant_polygon": [list(p) for p in self.remnant_polygon],
            "remnant_source_job": self.remnant_source_job,
            "remnant_date": self.remnant_date,
            "keepout_zones": [z.to_dict() for z in self.keepout_zones],
            "defect_zones": [z.to_dict() for z in self.defect_zones],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Sheet":
        return cls(
            id=d["id"],
            index=int(d.get("index", 1)),
            width=float(d.get("width", 2500.0)),
            height=float(d.get("height", 1250.0)),
            thickness=float(d.get("thickness", 0.0)),
            material=d.get("material", ""),
            edge_margin=float(d.get("edge_margin", 10.0)),
            grain_direction=d.get("grain_direction"),
            is_remnant=bool(d.get("is_remnant", False)),
            remnant_polygon=[tuple(p) for p in d.get("remnant_polygon", [])],
            remnant_source_job=d.get("remnant_source_job", ""),
            remnant_date=d.get("remnant_date", ""),
            keepout_zones=[Zone.from_dict(z) for z in d.get("keepout_zones", [])],
            defect_zones=[Zone.from_dict(z) for z in d.get("defect_zones", [])],
        )


@dataclass
class MachineProfile:
    """User-editable machine profile loaded from JSON. No hardcoded shop values in code."""
    name: str = "Example — edit before use"
    description: str = "Example plasma machine profile — edit all values for your shop before use."
    cutting_process: str = "plasma"  # "plasma" (leads required) or "laser" (no lead-in/out)
    kerf_enabled: bool = True
    kerf_width: float = 1.5
    cut_speed_mm_min: Optional[float] = None
    pierce_delay_s: Optional[float] = None
    pierce_height_mm: Optional[float] = None
    cut_height_mm: Optional[float] = None
    external_ccw: bool = True
    internal_cw: bool = True
    lead_in: LeadSettings = field(default_factory=lambda: LeadSettings(enabled=True, style=LeadStyle.ARC, length=6.0, angle_deg=45.0, radius=4.0))
    lead_out: LeadSettings = field(default_factory=lambda: LeadSettings(enabled=True, style=LeadStyle.STRAIGHT, length=3.0, angle_deg=30.0, radius=3.0))
    relative_hole_leads: bool = False
    min_hole_diameter: float = 4.0
    min_internal_radius: float = 2.0
    min_cut_spacing: float = 3.0
    travel_x: float = 3000.0
    travel_y: float = 1500.0
    postprocessor_name: str = ""

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "description": self.description,
            "cutting_process": self.cutting_process,
            "kerf_enabled": self.kerf_enabled,
            "kerf_width": self.kerf_width,
            "cut_speed_mm_min": self.cut_speed_mm_min,
            "pierce_delay_s": self.pierce_delay_s,
            "pierce_height_mm": self.pierce_height_mm,
            "cut_height_mm": self.cut_height_mm,
            "external_ccw": self.external_ccw,
            "internal_cw": self.internal_cw,
            "lead_in": self.lead_in.to_dict(),
            "lead_out": self.lead_out.to_dict(),
            "relative_hole_leads": self.relative_hole_leads,
            "min_hole_diameter": self.min_hole_diameter,
            "min_internal_radius": self.min_internal_radius,
            "min_cut_spacing": self.min_cut_spacing,
            "travel_x": self.travel_x,
            "travel_y": self.travel_y,
            "postprocessor_name": self.postprocessor_name,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "MachineProfile":
        raw_proc = str(d.get("cutting_process", "plasma")).strip().lower()
        cutting_process = "laser" if raw_proc == "laser" else "plasma"
        return cls(
            name=d.get("name", "Example — edit before use"),
            description=d.get("description", ""),
            cutting_process=cutting_process,
            kerf_enabled=bool(d.get("kerf_enabled", True)),
            kerf_width=float(d.get("kerf_width", 1.5)),
            cut_speed_mm_min=d.get("cut_speed_mm_min"),
            pierce_delay_s=d.get("pierce_delay_s"),
            pierce_height_mm=d.get("pierce_height_mm"),
            cut_height_mm=d.get("cut_height_mm"),
            external_ccw=bool(d.get("external_ccw", True)),
            internal_cw=bool(d.get("internal_cw", True)),
            lead_in=LeadSettings.from_dict(d["lead_in"]) if "lead_in" in d else LeadSettings(),
            lead_out=LeadSettings.from_dict(d["lead_out"]) if "lead_out" in d else LeadSettings(style=LeadStyle.STRAIGHT, length=3.0),
            relative_hole_leads=bool(d.get("relative_hole_leads", False)),
            min_hole_diameter=float(d.get("min_hole_diameter", 4.0)),
            min_internal_radius=float(d.get("min_internal_radius", 2.0)),
            min_cut_spacing=float(d.get("min_cut_spacing", 3.0)),
            travel_x=float(d.get("travel_x", 3000.0)),
            travel_y=float(d.get("travel_y", 1500.0)),
            postprocessor_name=d.get("postprocessor_name", ""),
        )


@dataclass
class NestingSettings:
    part_gap: float = 5.0
    sheet_edge_margin: float = 10.0
    hole_clearance: float = 5.0
    keepout_clearance: float = 5.0
    chord_tolerance: float = 0.1
    seed: int = 42
    time_limit_s: float = 15.0
    enable_hole_nesting: bool = False
    enable_common_line: bool = False
    enable_microjoints: bool = False
    microjoint_count: int = 2
    microjoint_length: float = 2.0
    enable_heat_spread: bool = False
    enable_marking: bool = False
    sheets_available: int = 10

    def to_dict(self) -> dict:
        return {
            "part_gap": self.part_gap,
            "sheet_edge_margin": self.sheet_edge_margin,
            "hole_clearance": self.hole_clearance,
            "keepout_clearance": self.keepout_clearance,
            "chord_tolerance": self.chord_tolerance,
            "seed": self.seed,
            "time_limit_s": self.time_limit_s,
            "enable_hole_nesting": self.enable_hole_nesting,
            "enable_common_line": self.enable_common_line,
            "enable_microjoints": self.enable_microjoints,
            "microjoint_count": self.microjoint_count,
            "microjoint_length": self.microjoint_length,
            "enable_heat_spread": self.enable_heat_spread,
            "enable_marking": self.enable_marking,
            "sheets_available": self.sheets_available,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "NestingSettings":
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})


@dataclass
class Job:
    id: str = field(default_factory=new_id)
    name: str = "UntitledJob"
    parts: Dict[str, SourcePart] = field(default_factory=dict)
    instances: Dict[str, PartInstance] = field(default_factory=dict)
    sheets: List[Sheet] = field(default_factory=lambda: [Sheet(index=1)])
    layers: Dict[str, LayerInfo] = field(default_factory=dict)  # keyed by layer_id
    machine_profile: MachineProfile = field(default_factory=MachineProfile)
    nesting_settings: NestingSettings = field(default_factory=NestingSettings)
    revision_history: List[Dict[str, Any]] = field(default_factory=list)
    file_path: Optional[str] = None

    def get_layer_for_instance(self, instance_id: str) -> Optional[LayerInfo]:
        inst = self.instances.get(instance_id)
        if not inst:
            return None
        return self.layers.get(inst.layer_id)

    def instances_on_sheet(self, sheet_id: str) -> List[PartInstance]:
        return [inst for inst in self.instances.values() if inst.sheet_id == sheet_id]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "parts": {k: v.to_dict() for k, v in self.parts.items()},
            "instances": {k: v.to_dict() for k, v in self.instances.items()},
            "sheets": [s.to_dict() for s in self.sheets],
            "layers": {k: v.to_dict() for k, v in self.layers.items()},
            "machine_profile": self.machine_profile.to_dict(),
            "nesting_settings": self.nesting_settings.to_dict(),
            "revision_history": list(self.revision_history),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Job":
        return cls(
            id=d.get("id", new_id()),
            name=d.get("name", "UntitledJob"),
            parts={k: SourcePart.from_dict(v) for k, v in d.get("parts", {}).items()},
            instances={k: PartInstance.from_dict(v) for k, v in d.get("instances", {}).items()},
            sheets=[Sheet.from_dict(s) for s in d.get("sheets", [])] or [Sheet(index=1)],
            layers={k: LayerInfo.from_dict(v) for k, v in d.get("layers", {}).items()},
            machine_profile=MachineProfile.from_dict(d["machine_profile"]) if "machine_profile" in d else MachineProfile(),
            nesting_settings=NestingSettings.from_dict(d["nesting_settings"]) if "nesting_settings" in d else NestingSettings(),
            revision_history=list(d.get("revision_history", [])),
        )
