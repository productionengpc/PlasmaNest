"""CutOp simulation engine with rapids vs cuts distinction and step-by-step playback."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from core.geometry import Point2D, sample_primitives
from core.models import CutOp, Job, LeadKind


@dataclass
class SimSegment:
    start: Point2D
    end: Point2D
    is_rapid: bool
    op_id: str
    sequence_number: int
    instance_id: str
    contour_id: str
    role: str  # "rapid", "lead_in", "profile", "lead_out"


def build_sheet_simulation(job: Job, sheet_id: str, chord_tol: float = 0.25) -> List[SimSegment]:
    """Build ordered simulation segments directly from the sheet's CutOp list."""
    insts = job.instances_on_sheet(sheet_id)
    inst_by_id = {i.id: i for i in insts}

    all_ops: List[CutOp] = []
    for inst in insts:
        all_ops.extend(inst.cut_ops)
    all_ops.sort(key=lambda o: o.sequence_number)

    segments: List[SimSegment] = []
    torch = Point2D(0.0, 0.0)

    for op in all_ops:
        inst = inst_by_id.get(op.instance_id)
        if inst is None:
            continue
        contours = inst.kerf_contours if inst.kerf_contours else inst.contours
        contour = next((c for c in contours if c.id == op.contour_id), None)
        if contour is None or not contour.primitives:
            continue

        lead_in = next((l for l in inst.leads if l.contour_id == contour.id and l.kind == LeadKind.IN), None)
        lead_out = next((l for l in inst.leads if l.contour_id == contour.id and l.kind == LeadKind.OUT), None)

        # Determine pierce / start point
        if lead_in and lead_in.primitives:
            pierce = lead_in.primitives[0].start_point()
        else:
            pierce = contour.primitives[0].start_point()

        # Rapid move from current torch position to pierce point
        if torch.distance_to(pierce) > 1e-6:
            segments.append(
                SimSegment(
                    start=torch,
                    end=pierce,
                    is_rapid=True,
                    op_id=op.id,
                    sequence_number=op.sequence_number,
                    instance_id=inst.id,
                    contour_id=contour.id,
                    role="rapid",
                )
            )
            torch = pierce

        # Lead-in cut
        if lead_in and lead_in.primitives:
            pts = sample_primitives(lead_in.primitives, chord_tol=chord_tol)
            for i in range(len(pts) - 1):
                segments.append(
                    SimSegment(
                        start=pts[i],
                        end=pts[i + 1],
                        is_rapid=False,
                        op_id=op.id,
                        sequence_number=op.sequence_number,
                        instance_id=inst.id,
                        contour_id=contour.id,
                        role="lead_in",
                    )
                )
            if pts:
                torch = pts[-1]

        # Profile cut
        c_pts = sample_primitives(contour.primitives, chord_tol=chord_tol)
        for i in range(len(c_pts) - 1):
            segments.append(
                SimSegment(
                    start=c_pts[i],
                    end=c_pts[i + 1],
                    is_rapid=False,
                    op_id=op.id,
                    sequence_number=op.sequence_number,
                    instance_id=inst.id,
                    contour_id=contour.id,
                    role="profile",
                )
            )
        if c_pts:
            torch = c_pts[-1]

        # Lead-out cut
        if lead_out and lead_out.primitives:
            pts = sample_primitives(lead_out.primitives, chord_tol=chord_tol)
            for i in range(len(pts) - 1):
                segments.append(
                    SimSegment(
                        start=pts[i],
                        end=pts[i + 1],
                        is_rapid=False,
                        op_id=op.id,
                        sequence_number=op.sequence_number,
                        instance_id=inst.id,
                        contour_id=contour.id,
                        role="lead_out",
                    )
                )
            if pts:
                torch = pts[-1]

    return segments


class SimulationPlayer:
    """Stateful playback controller for a sheet's SimSegment sequence."""

    def __init__(self, segments: List[SimSegment]):
        self.segments = segments
        self.index: int = 0
        self.playing: bool = False
        self.speed: float = 1.0

    def play(self) -> None:
        self.playing = True

    def pause(self) -> None:
        self.playing = False

    def stop(self) -> None:
        self.playing = False
        self.index = 0

    def step_forward(self) -> Optional[SimSegment]:
        if self.index >= len(self.segments):
            self.playing = False
            return None
        seg = self.segments[self.index]
        self.index += 1
        return seg

    def step_back(self) -> Optional[SimSegment]:
        if self.index <= 0:
            return None
        self.index -= 1
        return self.segments[self.index]

    @property
    def done(self) -> bool:
        return self.index >= len(self.segments)

