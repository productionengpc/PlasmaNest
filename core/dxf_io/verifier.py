"""Post-export DXF verifier: reopens exported DXF with ezdxf and enforces the full layer contract."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import ezdxf

from core.dxf_io.exporter import NESTAPP_ID
from core.dxf_io.importer import _extract_entities, _primitive_signature
from core.geometry import primitives_bbox
from core.layers import _FORBIDDEN_RE, is_global_layer


@dataclass
class VerificationCheck:
    name: str
    passed: bool
    detail: str


@dataclass
class VerificationResult:
    passed: bool
    dxf_path: str
    manifest_path: str
    checks: List[VerificationCheck] = field(default_factory=list)
    errors: List[str] = field(default_factory=list)


def _parse_nestapp_xdata(entity) -> Optional[Dict[str, str]]:
    if not entity.has_xdata(NESTAPP_ID):
        return None
    tags = entity.get_xdata(NESTAPP_ID)
    data: Dict[str, str] = {}
    for code, val in tags:
        if code == 1000 and isinstance(val, str) and "=" in val:
            k, v = val.split("=", 1)
            data[k] = v
    return data


def verify_exported_sheet(
    dxf_path: str | Path,
    manifest_path: str | Path,
    bbox_tol_mm: float = 0.001,
) -> VerificationResult:
    """Reopen an exported DXF with ezdxf and verify all acceptance-critical layer & geometry invariants."""
    dxf_p = Path(dxf_path)
    man_p = Path(manifest_path)
    checks: List[VerificationCheck] = []
    errors: List[str] = []

    if not dxf_p.exists() or not man_p.exists():
        errors.append("DXF or manifest file missing.")
        return VerificationResult(False, str(dxf_p), str(man_p), checks, errors)

    manifest = json.loads(man_p.read_text(encoding="utf-8"))
    doc = ezdxf.readfile(str(dxf_p))

    # 0. ezdxf audit
    auditor = doc.audit()
    audit_ok = len(auditor.errors) == 0
    checks.append(VerificationCheck("ezdxf_audit", audit_ok, f"{len(auditor.errors)} audit error(s)"))
    if not audit_ok:
        errors.extend([f"DXF audit error: {e}" for e in auditor.errors])

    # 0b. AutoCAD-safe layer names (no '^', ',', control chars, or forbidden symbols)
    bad_layer_names = [
        l.dxf.name
        for l in doc.layers
        if l.dxf.name not in ("0", "Defpoints")
        and (len(l.dxf.name) > 255 or _FORBIDDEN_RE.search(l.dxf.name))
    ]
    names_ok = len(bad_layer_names) == 0
    checks.append(
        VerificationCheck(
            "autocad_safe_layer_names",
            names_ok,
            "All layer names are AutoCAD-safe" if names_ok else f"Invalid AutoCAD layer name(s): {', '.join(bad_layer_names)}",
        )
    )
    if not names_ok:
        errors.append(f"Invalid AutoCAD layer name(s): {', '.join(bad_layer_names)}")

    # 1. Every expected layer exists exactly once
    layer_names = [l.dxf.name for l in doc.layers]
    expected_instances: Dict[str, Dict[str, Any]] = {
        item["instance_id"]: item for item in manifest.get("instances", [])
    }
    layer_errors: List[str] = []
    for iid, item in expected_instances.items():
        lname = item["layer"]
        cnt = layer_names.count(lname)
        if cnt != 1:
            layer_errors.append(f"Expected layer '{lname}' count={cnt} (expected 1).")
        else:
            dxf_l = doc.layers.get(lname)
            if bool(dxf_l.is_on()) != bool(item["visible"]):
                layer_errors.append(f"Layer '{lname}' visibility mismatch.")
            if bool(dxf_l.is_locked()) != bool(item["locked"]):
                layer_errors.append(f"Layer '{lname}' lock flag mismatch.")
    checks.append(
        VerificationCheck(
            "expected_layers_exist_once",
            len(layer_errors) == 0,
            "All expected instance layers exist once with matching state" if not layer_errors else "; ".join(layer_errors),
        )
    )
    errors.extend(layer_errors)

    # Inspect every modelspace entity
    msp = doc.modelspace()
    actual_counts: Dict[str, Dict[str, int]] = {
        iid: {"profile": 0, "lead_in": 0, "lead_out": 0} for iid in expected_instances
    }
    actual_profile_entities: Dict[str, list] = {iid: [] for iid in expected_instances}
    wrong_layer_errors: List[str] = []
    global_layer_errors: List[str] = []
    duplicate_errors: List[str] = []
    seen_sigs: Dict[Tuple, str] = {}

    for ent in msp:
        lname = ent.dxf.layer
        xdata = _parse_nestapp_xdata(ent)
        role = xdata.get("role") if xdata else None
        iid = xdata.get("instance_id") if xdata else None
        is_shared = bool(xdata and xdata.get("shared_instances"))

        # Check 4: No leads or profiles on "_" global layers
        if is_global_layer(lname):
            if role in ("profile", "lead_in", "lead_out"):
                global_layer_errors.append(
                    f"Entity {ent.dxftype()} with role='{role}' found on global layer '{lname}'."
                )
            continue

        # Non-global entity must belong to an expected instance layer
        if role in ("profile", "lead_in", "lead_out"):
            if iid not in expected_instances:
                wrong_layer_errors.append(f"Entity on '{lname}' references unknown instance_id '{iid}'.")
                continue
            exp_layer = expected_instances[iid]["layer"]
            if lname != exp_layer:
                wrong_layer_errors.append(
                    f"Entity role='{role}' for instance {iid} is on layer '{lname}', expected '{exp_layer}'."
                )
            actual_counts[iid][role] += 1
            if role == "profile":
                actual_profile_entities[iid].append(ent)

            # Check 5: No duplicate entities unless intentionally shared
            if not is_shared:
                from collections import Counter

                prims = []
                _extract_entities([ent], 1.0, prims, Counter(), [0], [0])
                for p in prims:
                    sig = (role, _primitive_signature(p, ndigits=3))
                    if sig in seen_sigs:
                        duplicate_errors.append(
                            f"Duplicate {role} entity detected on layer '{lname}' (also on '{seen_sigs[sig]}')."
                        )
                    else:
                        seen_sigs[sig] = lname
        else:
            # Unexpected entity without NESTAPP role on an instance layer
            wrong_layer_errors.append(f"Entity {ent.dxftype()} on layer '{lname}' is missing valid NESTAPP XDATA.")

    # Check 2 & 3: Every profile, lead_in, lead_out on its instance layer and counts match manifest
    count_errors: List[str] = []
    for iid, item in expected_instances.items():
        exp_c = item["entity_counts"]
        act_c = actual_counts[iid]
        for role in ("profile", "lead_in", "lead_out"):
            if act_c[role] != exp_c[role]:
                count_errors.append(
                    f"Instance {iid} ({item['layer']}) {role} count mismatch: actual={act_c[role]}, manifest={exp_c[role]}."
                )

    checks.append(
        VerificationCheck(
            "entities_on_correct_instance_layers",
            len(wrong_layer_errors) == 0,
            "All profile and lead entities sit on their instance's layer" if not wrong_layer_errors else "; ".join(wrong_layer_errors),
        )
    )
    errors.extend(wrong_layer_errors)

    checks.append(
        VerificationCheck(
            "manifest_entity_counts_match",
            len(count_errors) == 0,
            "All profile, lead_in, and lead_out counts match manifest" if not count_errors else "; ".join(count_errors),
        )
    )
    errors.extend(count_errors)

    checks.append(
        VerificationCheck(
            "no_leads_or_profiles_on_global_layers",
            len(global_layer_errors) == 0,
            "No leads or profiles on '_' layers" if not global_layer_errors else "; ".join(global_layer_errors),
        )
    )
    errors.extend(global_layer_errors)

    checks.append(
        VerificationCheck(
            "no_unexpected_duplicates",
            len(duplicate_errors) == 0,
            "No unexpected duplicate entities" if not duplicate_errors else "; ".join(duplicate_errors),
        )
    )
    errors.extend(duplicate_errors)

    # Check 6: Each instance's profile bounding box matches expected within 0.001 mm
    bbox_errors: List[str] = []
    for iid, item in expected_instances.items():
        ents = actual_profile_entities[iid]
        if not ents:
            continue
        from collections import Counter

        prims = []
        _extract_entities(ents, 1.0, prims, Counter(), [0], [0])
        act_bb = primitives_bbox(prims)
        exp_bb = item["expected_profile_bbox"]
        for axis, a_val, e_val in zip(("min_x", "min_y", "max_x", "max_y"), act_bb, exp_bb):
            if abs(a_val - e_val) > bbox_tol_mm:
                bbox_errors.append(
                    f"Instance {iid} ({item['layer']}) bbox {axis} mismatch: actual={a_val:.6f}, expected={e_val:.6f} (tol={bbox_tol_mm})."
                )

    checks.append(
        VerificationCheck(
            "profile_bboxes_within_0_001mm",
            len(bbox_errors) == 0,
            f"All profile bounding boxes match within {bbox_tol_mm} mm" if not bbox_errors else "; ".join(bbox_errors),
        )
    )
    errors.extend(bbox_errors)

    return VerificationResult(
        passed=(len(errors) == 0),
        dxf_path=str(dxf_p),
        manifest_path=str(man_p),
        checks=checks,
        errors=errors,
    )

