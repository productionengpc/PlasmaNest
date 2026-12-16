"""Exact 2D curve primitives, rigid transforms, and conservative polygonization."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from typing import Iterable, List, Sequence, Tuple, Union

from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union


@dataclass(frozen=True)
class Point2D:
    x: float
    y: float

    def distance_to(self, other: "Point2D") -> float:
        return math.hypot(self.x - other.x, self.y - other.y)

    def as_tuple(self) -> Tuple[float, float]:
        return (self.x, self.y)


@dataclass(frozen=True)
class Transform2D:
    """Rigid 2D transform: optional mirror about Y axis, then rotate (CCW deg), then translate."""
    x: float = 0.0
    y: float = 0.0
    rotation_deg: float = 0.0
    mirrored: bool = False

    def apply_point(self, pt: Point2D) -> Point2D:
        px = -pt.x if self.mirrored else pt.x
        py = pt.y
        rad = math.radians(self.rotation_deg)
        c = math.cos(rad)
        s = math.sin(rad)
        rx = px * c - py * s + self.x
        ry = px * s + py * c + self.y
        return Point2D(rx, ry)

    def apply_vector(self, vx: float, vy: float) -> Tuple[float, float]:
        px = -vx if self.mirrored else vx
        py = vy
        rad = math.radians(self.rotation_deg)
        c = math.cos(rad)
        s = math.sin(rad)
        return (px * c - py * s, px * s + py * c)

    def apply_angle_deg(self, angle_deg: float) -> float:
        if self.mirrored:
            # Mirroring across Y axis maps angle a -> 180 - a
            a = 180.0 - angle_deg
        else:
            a = angle_deg
        return (a + self.rotation_deg) % 360.0

    def compose(self, outer: "Transform2D") -> "Transform2D":
        """Compose self followed by outer: outer(self(p))."""
        p0 = outer.apply_point(self.apply_point(Point2D(0.0, 0.0)))
        mirrored = self.mirrored ^ outer.mirrored
        if outer.mirrored:
            rot = (outer.rotation_deg - self.rotation_deg) % 360.0
        else:
            rot = (outer.rotation_deg + self.rotation_deg) % 360.0
        return Transform2D(x=p0.x, y=p0.y, rotation_deg=rot, mirrored=mirrored)

    def to_dict(self) -> dict:
        return {
            "x": self.x,
            "y": self.y,
            "rotation_deg": self.rotation_deg,
            "mirrored": self.mirrored,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Transform2D":
        return cls(
            x=float(d.get("x", 0.0)),
            y=float(d.get("y", 0.0)),
            rotation_deg=float(d.get("rotation_deg", 0.0)),
            mirrored=bool(d.get("mirrored", False)),
        )


def rotate_transform_about_point(
    tf: Transform2D,
    cx: float,
    cy: float,
    delta_deg: float,
) -> Transform2D:
    """Return a Transform2D representing `tf` rotated by `delta_deg` CCW about CAD pivot (cx, cy)."""
    rad = math.radians(delta_deg)
    c = math.cos(rad)
    s = math.sin(rad)
    outer = Transform2D(
        x=cx - (cx * c - cy * s),
        y=cy - (cx * s + cy * c),
        rotation_deg=delta_deg % 360.0,
        mirrored=False,
    )
    return tf.compose(outer)


@dataclass(frozen=True)
class LineSeg:
    start: Point2D
    end: Point2D

    @property
    def length(self) -> float:
        return self.start.distance_to(self.end)

    def start_point(self) -> Point2D:
        return self.start

    def end_point(self) -> Point2D:
        return self.end

    def reversed(self) -> "LineSeg":
        return LineSeg(self.end, self.start)

    def transformed(self, tf: Transform2D) -> "LineSeg":
        return LineSeg(tf.apply_point(self.start), tf.apply_point(self.end))

    def sample_points(self, chord_tol: float = 0.1) -> List[Point2D]:
        return [self.start, self.end]

    def bbox(self) -> Tuple[float, float, float, float]:
        return (
            min(self.start.x, self.end.x),
            min(self.start.y, self.end.y),
            max(self.start.x, self.end.x),
            max(self.start.y, self.end.y),
        )

    def tangent_at_start(self) -> Tuple[float, float]:
        dx = self.end.x - self.start.x
        dy = self.end.y - self.start.y
        L = math.hypot(dx, dy)
        return (dx / L, dy / L) if L > 1e-12 else (1.0, 0.0)

    def tangent_at_end(self) -> Tuple[float, float]:
        return self.tangent_at_start()

    def to_dict(self) -> dict:
        return {"type": "line", "start": [self.start.x, self.start.y], "end": [self.end.x, self.end.y]}


@dataclass(frozen=True)
class ArcSeg:
    """Exact circular arc. Angles in degrees [0, 360). ccw=True means sweep from start_angle to end_angle CCW."""
    center: Point2D
    radius: float
    start_angle_deg: float
    end_angle_deg: float
    ccw: bool = True

    def sweep_deg(self) -> float:
        if self.ccw:
            s = (self.end_angle_deg - self.start_angle_deg) % 360.0
            return s if s > 1e-9 else 360.0
        else:
            s = (self.start_angle_deg - self.end_angle_deg) % 360.0
            return s if s > 1e-9 else 360.0

    @property
    def length(self) -> float:
        return self.radius * math.radians(self.sweep_deg())

    def _point_at_deg(self, deg: float) -> Point2D:
        r = math.radians(deg)
        return Point2D(self.center.x + self.radius * math.cos(r), self.center.y + self.radius * math.sin(r))

    def start_point(self) -> Point2D:
        return self._point_at_deg(self.start_angle_deg)

    def end_point(self) -> Point2D:
        return self._point_at_deg(self.end_angle_deg)

    def reversed(self) -> "ArcSeg":
        return ArcSeg(
            center=self.center,
            radius=self.radius,
            start_angle_deg=self.end_angle_deg,
            end_angle_deg=self.start_angle_deg,
            ccw=not self.ccw,
        )

    def transformed(self, tf: Transform2D) -> "ArcSeg":
        new_center = tf.apply_point(self.center)
        new_start = tf.apply_angle_deg(self.start_angle_deg)
        new_end = tf.apply_angle_deg(self.end_angle_deg)
        new_ccw = (not self.ccw) if tf.mirrored else self.ccw
        return ArcSeg(
            center=new_center,
            radius=self.radius,
            start_angle_deg=new_start,
            end_angle_deg=new_end,
            ccw=new_ccw,
        )

    def sample_points(self, chord_tol: float = 0.1) -> List[Point2D]:
        sweep_rad = math.radians(self.sweep_deg())
        if self.radius <= 1e-9:
            return [self.start_point(), self.end_point()]
        # Max angle per chord for sagitta <= chord_tol: sagitta = R*(1 - cos(dtheta/2))
        ratio = max(0.0, min(1.0, 1.0 - chord_tol / self.radius))
        max_dtheta = 2.0 * math.acos(ratio) if ratio < 1.0 else math.pi / 4.0
        max_dtheta = max(max_dtheta, 1e-3)
        steps = max(2, int(math.ceil(sweep_rad / max_dtheta)))
        pts: List[Point2D] = []
        sign = 1.0 if self.ccw else -1.0
        sweep_d = self.sweep_deg()
        for i in range(steps + 1):
            deg = self.start_angle_deg + sign * sweep_d * (i / steps)
            pts.append(self._point_at_deg(deg))
        return pts

    def bbox(self) -> Tuple[float, float, float, float]:
        pts = [self.start_point(), self.end_point()]
        # Check cardinal angles 0, 90, 180, 270
        for card in (0.0, 90.0, 180.0, 270.0):
            if self._contains_angle(card):
                pts.append(self._point_at_deg(card))
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def _contains_angle(self, deg: float) -> bool:
        sweep = self.sweep_deg()
        if self.ccw:
            delta = (deg - self.start_angle_deg) % 360.0
        else:
            delta = (self.start_angle_deg - deg) % 360.0
        return delta <= sweep + 1e-9

    def tangent_at_start(self) -> Tuple[float, float]:
        r = math.radians(self.start_angle_deg)
        if self.ccw:
            return (-math.sin(r), math.cos(r))
        return (math.sin(r), -math.cos(r))

    def tangent_at_end(self) -> Tuple[float, float]:
        r = math.radians(self.end_angle_deg)
        if self.ccw:
            return (-math.sin(r), math.cos(r))
        return (math.sin(r), -math.cos(r))

    def to_dict(self) -> dict:
        return {
            "type": "arc",
            "center": [float(self.center.x), float(self.center.y)],
            "radius": float(self.radius),
            "start_angle_deg": float(self.start_angle_deg),
            "end_angle_deg": float(self.end_angle_deg),
            "ccw": bool(self.ccw),
        }


@dataclass(frozen=True)
class CircleSeg:
    """Exact full circle."""
    center: Point2D
    radius: float
    ccw: bool = True

    @property
    def length(self) -> float:
        return 2.0 * math.pi * self.radius

    def start_point(self) -> Point2D:
        return Point2D(self.center.x + self.radius, self.center.y)

    def end_point(self) -> Point2D:
        return self.start_point()

    def reversed(self) -> "CircleSeg":
        return CircleSeg(center=self.center, radius=self.radius, ccw=not self.ccw)

    def transformed(self, tf: Transform2D) -> "CircleSeg":
        return CircleSeg(
            center=tf.apply_point(self.center),
            radius=self.radius,
            ccw=(not self.ccw) if tf.mirrored else self.ccw,
        )

    def sample_points(self, chord_tol: float = 0.1) -> List[Point2D]:
        if self.radius <= 1e-9:
            return [self.center]
        ratio = max(0.0, min(1.0, 1.0 - chord_tol / self.radius))
        max_dtheta = 2.0 * math.acos(ratio) if ratio < 1.0 else math.pi / 4.0
        max_dtheta = max(max_dtheta, 1e-3)
        steps = max(12, int(math.ceil(2.0 * math.pi / max_dtheta)))
        sign = 1.0 if self.ccw else -1.0
        pts = [
            Point2D(
                self.center.x + self.radius * math.cos(sign * 2.0 * math.pi * i / steps),
                self.center.y + self.radius * math.sin(sign * 2.0 * math.pi * i / steps),
            )
            for i in range(steps + 1)
        ]
        return pts

    def bbox(self) -> Tuple[float, float, float, float]:
        return (
            self.center.x - self.radius,
            self.center.y - self.radius,
            self.center.x + self.radius,
            self.center.y + self.radius,
        )

    def to_dict(self) -> dict:
        return {
            "type": "circle",
            "center": [self.center.x, self.center.y],
            "radius": self.radius,
            "ccw": self.ccw,
        }


@dataclass(frozen=True)
class EllipseSeg:
    """Exact ellipse or elliptical arc matching DXF ELLIPSE parameterization."""
    center: Point2D
    major_axis: Point2D  # vector from center to major endpoint
    ratio: float  # minor / major
    start_param: float = 0.0
    end_param: float = 2.0 * math.pi
    ccw: bool = True

    def _point_at(self, t: float) -> Point2D:
        ux, uy = self.major_axis.x, self.major_axis.y
        # minor axis is rotated +90 deg scaled by ratio
        vx, vy = -uy * self.ratio, ux * self.ratio
        return Point2D(
            self.center.x + ux * math.cos(t) + vx * math.sin(t),
            self.center.y + uy * math.cos(t) + vy * math.sin(t),
        )

    def _sweep(self) -> float:
        two_pi = 2.0 * math.pi
        if self.ccw:
            s = (self.end_param - self.start_param) % two_pi
            return s if s > 1e-9 else two_pi
        else:
            s = (self.start_param - self.end_param) % two_pi
            return s if s > 1e-9 else two_pi

    def start_point(self) -> Point2D:
        return self._point_at(self.start_param)

    def end_point(self) -> Point2D:
        return self._point_at(self.end_param)

    def reversed(self) -> "EllipseSeg":
        return EllipseSeg(
            center=self.center,
            major_axis=self.major_axis,
            ratio=self.ratio,
            start_param=self.end_param,
            end_param=self.start_param,
            ccw=not self.ccw,
        )

    def transformed(self, tf: Transform2D) -> "EllipseSeg":
        new_center = tf.apply_point(self.center)
        mx, my = tf.apply_vector(self.major_axis.x, self.major_axis.y)
        if tf.mirrored:
            # Mirroring flips the minor axis orientation relative to +90 deg of major_axis
            # So parameter t -> -t keeps the exact point!
            return EllipseSeg(
                center=new_center,
                major_axis=Point2D(mx, my),
                ratio=self.ratio,
                start_param=(-self.start_param) % (2.0 * math.pi),
                end_param=(-self.end_param) % (2.0 * math.pi),
                ccw=not self.ccw,
            )
        return EllipseSeg(
            center=new_center,
            major_axis=Point2D(mx, my),
            ratio=self.ratio,
            start_param=self.start_param,
            end_param=self.end_param,
            ccw=self.ccw,
        )

    def sample_points(self, chord_tol: float = 0.1) -> List[Point2D]:
        a = math.hypot(self.major_axis.x, self.major_axis.y)
        if a <= 1e-9:
            return [self.center]
        ratio_c = max(0.0, min(1.0, 1.0 - chord_tol / a))
        max_dt = 2.0 * math.acos(ratio_c) if ratio_c < 1.0 else math.pi / 4.0
        max_dt = max(max_dt, 1e-3)
        sweep = self._sweep()
        steps = max(12, int(math.ceil(sweep / max_dt)))
        sign = 1.0 if self.ccw else -1.0
        return [self._point_at(self.start_param + sign * sweep * (i / steps)) for i in range(steps + 1)]

    @property
    def length(self) -> float:
        pts = self.sample_points(chord_tol=0.01)
        return sum(pts[i].distance_to(pts[i + 1]) for i in range(len(pts) - 1))

    def bbox(self) -> Tuple[float, float, float, float]:
        pts = self.sample_points(chord_tol=0.005)
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def to_dict(self) -> dict:
        return {
            "type": "ellipse",
            "center": [self.center.x, self.center.y],
            "major_axis": [self.major_axis.x, self.major_axis.y],
            "ratio": self.ratio,
            "start_param": self.start_param,
            "end_param": self.end_param,
            "ccw": self.ccw,
        }


@dataclass(frozen=True)
class SplineSeg:
    """Exact B-spline curve stored by degree, control points, knots, and optional weights."""
    degree: int
    control_points: Tuple[Point2D, ...]
    knots: Tuple[float, ...]
    weights: Tuple[float, ...] = ()

    def _eval_bspline(self, u: float) -> Point2D:
        # Cox-de Boor evaluation (handles rational NURBS if weights present)
        p = self.degree
        n = len(self.control_points) - 1
        knots = self.knots
        if len(knots) < n + p + 2:
            # Fallback to clamped uniform knots
            knots = tuple([0.0] * (p + 1) + [i / max(1, n - p + 1) for i in range(1, n - p + 1)] + [1.0] * (p + 1))
        u_min, u_max = knots[p], knots[n + 1]
        u = max(u_min, min(u_max, u))
        if abs(u - u_max) < 1e-12:
            return self.control_points[-1]
        if abs(u - u_min) < 1e-12:
            return self.control_points[0]

        # Find knot span k
        k = p
        for i in range(p, n + 1):
            if knots[i] <= u < knots[i + 1]:
                k = i
                break

        has_w = len(self.weights) == len(self.control_points)
        d = []
        for j in range(0, p + 1):
            idx = k - p + j
            pt = self.control_points[idx]
            w = self.weights[idx] if has_w else 1.0
            d.append([pt.x * w, pt.y * w, w])

        for r in range(1, p + 1):
            for j in range(p, r - 1, -1):
                idx = k - p + j
                denom = knots[idx + 1 + p - r] - knots[idx]
                alpha = (u - knots[idx]) / denom if abs(denom) > 1e-15 else 0.0
                d[j] = [
                    (1.0 - alpha) * d[j - 1][c] + alpha * d[j][c]
                    for c in range(3)
                ]
        w_out = d[p][2] if abs(d[p][2]) > 1e-15 else 1.0
        return Point2D(d[p][0] / w_out, d[p][1] / w_out)

    def start_point(self) -> Point2D:
        return self.control_points[0]

    def end_point(self) -> Point2D:
        return self.control_points[-1]

    def reversed(self) -> "SplineSeg":
        cps = tuple(reversed(self.control_points))
        ws = tuple(reversed(self.weights)) if self.weights else ()
        if self.knots:
            k_min, k_max = self.knots[0], self.knots[-1]
            ks = tuple(k_min + k_max - k for k in reversed(self.knots))
        else:
            ks = ()
        return SplineSeg(degree=self.degree, control_points=cps, knots=ks, weights=ws)

    def transformed(self, tf: Transform2D) -> "SplineSeg":
        return SplineSeg(
            degree=self.degree,
            control_points=tuple(tf.apply_point(p) for p in self.control_points),
            knots=self.knots,
            weights=self.weights,
        )

    def sample_points(self, chord_tol: float = 0.1) -> List[Point2D]:
        n = len(self.control_points) - 1
        p = self.degree
        knots = self.knots
        if len(knots) < n + p + 2:
            u_min, u_max = 0.0, 1.0
        else:
            u_min, u_max = knots[p], knots[n + 1]
        # Estimate control polygon length for adaptive sampling
        ctrl_len = sum(
            self.control_points[i].distance_to(self.control_points[i + 1])
            for i in range(len(self.control_points) - 1)
        )
        steps = max(16, min(2048, int(math.ceil(ctrl_len / max(chord_tol * 2.0, 0.05))) + 16))
        pts = [self._eval_bspline(u_min + (u_max - u_min) * (i / steps)) for i in range(steps + 1)]
        return pts

    @property
    def length(self) -> float:
        pts = self.sample_points(chord_tol=0.01)
        return sum(pts[i].distance_to(pts[i + 1]) for i in range(len(pts) - 1))

    def bbox(self) -> Tuple[float, float, float, float]:
        pts = self.sample_points(chord_tol=0.005)
        xs = [p.x for p in pts]
        ys = [p.y for p in pts]
        return (min(xs), min(ys), max(xs), max(ys))

    def to_dict(self) -> dict:
        return {
            "type": "spline",
            "degree": self.degree,
            "control_points": [[p.x, p.y] for p in self.control_points],
            "knots": list(self.knots),
            "weights": list(self.weights),
        }


Primitive = Union[LineSeg, ArcSeg, CircleSeg, EllipseSeg, SplineSeg]


def primitive_from_dict(d: dict) -> Primitive:
    t = d["type"]
    if t == "line":
        return LineSeg(Point2D(*d["start"]), Point2D(*d["end"]))
    if t == "arc":
        return ArcSeg(
            center=Point2D(*d["center"]),
            radius=float(d["radius"]),
            start_angle_deg=float(d["start_angle_deg"]),
            end_angle_deg=float(d["end_angle_deg"]),
            ccw=bool(d.get("ccw", True)),
        )
    if t == "circle":
        return CircleSeg(
            center=Point2D(*d["center"]),
            radius=float(d["radius"]),
            ccw=bool(d.get("ccw", True)),
        )
    if t == "ellipse":
        return EllipseSeg(
            center=Point2D(*d["center"]),
            major_axis=Point2D(*d["major_axis"]),
            ratio=float(d["ratio"]),
            start_param=float(d.get("start_param", 0.0)),
            end_param=float(d.get("end_param", 2.0 * math.pi)),
            ccw=bool(d.get("ccw", True)),
        )
    if t == "spline":
        return SplineSeg(
            degree=int(d["degree"]),
            control_points=tuple(Point2D(*p) for p in d["control_points"]),
            knots=tuple(float(k) for k in d.get("knots", [])),
            weights=tuple(float(w) for w in d.get("weights", [])),
        )
    raise ValueError(f"Unknown primitive type: {t}")


def bulge_to_arc(p1: Point2D, p2: Point2D, bulge: float) -> Union[LineSeg, ArcSeg]:
    """Convert an LWPOLYLINE bulge segment to an exact ArcSeg (or LineSeg if bulge ~ 0)."""
    bulge = float(bulge)
    if abs(bulge) < 1e-12:
        return LineSeg(p1, p2)
    dx = p2.x - p1.x
    dy = p2.y - p1.y
    chord = math.hypot(dx, dy)
    if chord < 1e-12:
        return LineSeg(p1, p2)
    theta = 4.0 * math.atan(abs(bulge))
    radius = chord / (2.0 * math.sin(theta / 2.0))
    # Distance from midpoint to center along perpendicular
    h = radius * math.cos(theta / 2.0)
    mx = (p1.x + p2.x) * 0.5
    my = (p1.y + p2.y) * 0.5
    # Left normal of p1->p2 is (-dy/chord, dx/chord)
    nx = -dy / chord
    ny = dx / chord
    # If bulge > 0, arc is CCW; center is on left if theta < pi, right if theta > pi
    sign = 1.0 if bulge > 0 else -1.0
    cx = mx + sign * h * nx
    cy = my + sign * h * ny
    center = Point2D(cx, cy)
    start_angle = math.degrees(math.atan2(p1.y - cy, p1.x - cx)) % 360.0
    end_angle = math.degrees(math.atan2(p2.y - cy, p2.x - cx)) % 360.0
    return ArcSeg(center=center, radius=float(radius), start_angle_deg=float(start_angle), end_angle_deg=float(end_angle), ccw=bool(bulge > 0))


def sample_primitives(primitives: Sequence[Primitive], chord_tol: float = 0.1) -> List[Point2D]:
    """Sample a sequence of chained primitives into a polyline (deduplicating sub-micron CAD endpoint jitter)."""
    pts: List[Point2D] = []
    for prim in primitives:
        seg_pts = prim.sample_points(chord_tol=chord_tol)
        if not seg_pts:
            continue
        start_idx = 1 if (pts and pts[-1].distance_to(seg_pts[0]) < 1e-3) else 0
        for p in seg_pts[start_idx:]:
            if not pts or pts[-1].distance_to(p) >= 1e-4:
                pts.append(p)
    if len(pts) >= 2 and pts[0].distance_to(pts[-1]) < 1e-3:
        pts[-1] = pts[0]
    return pts


def signed_area(points: Sequence[Point2D]) -> float:
    """Shoelace signed area: positive = CCW, negative = CW."""
    if len(points) < 3:
        return 0.0
    area = 0.0
    n = len(points)
    for i in range(n):
        p1 = points[i]
        p2 = points[(i + 1) % n]
        area += p1.x * p2.y - p2.x * p1.y
    return 0.5 * area


def primitives_bbox(primitives: Sequence[Primitive]) -> Tuple[float, float, float, float]:
    if not primitives:
        return (0.0, 0.0, 0.0, 0.0)
    min_x = min_y = float("inf")
    max_x = max_y = float("-inf")
    for p in primitives:
        x0, y0, x1, y1 = p.bbox()
        min_x = min(min_x, x0)
        min_y = min(min_y, y0)
        max_x = max(max_x, x1)
        max_y = max(max_y, y1)
    return (min_x, min_y, max_x, max_y)


def primitives_to_polygon(primitives: Sequence[Primitive], chord_tol: float = 0.1, conservative_outward: bool = False) -> Polygon:
    """Build a Shapely Polygon from closed primitives.
    When conservative_outward=True, buffers outward by chord_tol so polygon approximation
    is guaranteed >= exact curve extent (never smaller than the part).
    """
    pts = sample_primitives(primitives, chord_tol=chord_tol)
    if len(pts) < 3:
        return Polygon()
    coords = [(p.x, p.y) for p in pts]
    if coords[0] != coords[-1]:
        coords.append(coords[0])
    poly = Polygon(coords)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if conservative_outward and not poly.is_empty:
        # Check if any curved primitive is present
        has_curve = any(not isinstance(p, LineSeg) for p in primitives)
        if has_curve:
            # Round join avoids miter-corner overshoots on small-radius arcs
            poly = poly.buffer(chord_tol, join_style=1, quad_segs=4)
    return poly


def primitives_hash(primitives: Sequence[Primitive]) -> str:
    """Deterministic SHA-256 hash of exact source primitives (to verify immutability)."""
    payload = json.dumps([p.to_dict() for p in primitives], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def reverse_primitives(primitives: Sequence[Primitive]) -> List[Primitive]:
    return [p.reversed() for p in reversed(primitives)]


def is_ccw(primitives: Sequence[Primitive], chord_tol: float = 0.05) -> bool:
    """Return True if a closed contour runs counter-clockwise."""
    if len(primitives) == 1 and isinstance(primitives[0], CircleSeg):
        return bool(primitives[0].ccw)
    pts = sample_primitives(primitives, chord_tol=chord_tol)
    return signed_area(pts) > 0.0


def ensure_orientation(primitives: Sequence[Primitive], ccw: bool, chord_tol: float = 0.05) -> List[Primitive]:
    """Ensure a closed contour's primitives run in the requested orientation (CCW or CW)."""
    if is_ccw(primitives, chord_tol=chord_tol) != ccw:
        return reverse_primitives(primitives)
    return list(primitives)
