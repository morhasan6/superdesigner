"""Pure geometry helpers for layout checks (no AutoCAD dependency, testable)."""

from __future__ import annotations

import math

# centimeters per drawing unit, by INSUNITS code (unitless assumed cm)
CM_PER_UNIT = {0: 1.0, 1: 2.54, 2: 30.48, 4: 0.1, 5: 1.0, 6: 100.0, 14: 10.0}

Rect = tuple[float, float, float, float]  # x1, y1, x2, y2
Seg = tuple[float, float, float, float]  # ax, ay, bx, by


def rect_gap(a: Rect, b: Rect) -> float:
    """Clear distance between two axis-aligned rects; negative = overlap depth."""
    dx = max(b[0] - a[2], a[0] - b[2])
    dy = max(b[1] - a[3], a[1] - b[3])
    if dx < 0 and dy < 0:
        return max(dx, dy)  # both negative: overlapping, value = -(smallest penetration)
    if dx < 0:
        return dy
    if dy < 0:
        return dx
    return math.hypot(dx, dy)


def shrink(r: Rect, d: float) -> Rect:
    return (r[0] + d, r[1] + d, r[2] - d, r[3] - d)


def point_in_rect(x: float, y: float, r: Rect) -> bool:
    return r[0] <= x <= r[2] and r[1] <= y <= r[3]


def _orient(ax, ay, bx, by, cx, cy):
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def segs_intersect(s: Seg, t: Seg) -> bool:
    ax, ay, bx, by = s
    cx, cy, dx, dy = t
    d1 = _orient(cx, cy, dx, dy, ax, ay)
    d2 = _orient(cx, cy, dx, dy, bx, by)
    d3 = _orient(ax, ay, bx, by, cx, cy)
    d4 = _orient(ax, ay, bx, by, dx, dy)
    return ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0))


def seg_hits_rect(s: Seg, r: Rect) -> bool:
    if point_in_rect(s[0], s[1], r) and point_in_rect(s[2], s[3], r):
        return True
    edges = [
        (r[0], r[1], r[2], r[1]), (r[2], r[1], r[2], r[3]),
        (r[2], r[3], r[0], r[3]), (r[0], r[3], r[0], r[1]),
    ]
    if point_in_rect(s[0], s[1], r) or point_in_rect(s[2], s[3], r):
        return True
    return any(segs_intersect(s, e) for e in edges)


def point_seg_dist(px, py, s: Seg) -> float:
    ax, ay, bx, by = s
    vx, vy = bx - ax, by - ay
    L2 = vx * vx + vy * vy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((px - ax) * vx + (py - ay) * vy) / L2))
    return math.hypot(px - (ax + t * vx), py - (ay + t * vy))


def rect_seg_dist(r: Rect, s: Seg) -> float:
    if seg_hits_rect(s, r):
        return 0.0
    corners = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    edges = [(*corners[i], *corners[(i + 1) % 4]) for i in range(4)]
    d = min(point_seg_dist(x, y, s) for x, y in corners)
    d = min(d, point_seg_dist(s[0], s[1], edges[0]), point_seg_dist(s[2], s[3], edges[0]))
    for e in edges:
        d = min(d, point_seg_dist(s[0], s[1], e), point_seg_dist(s[2], s[3], e))
    return d


def sector_hits_rect(cx, cy, r, a0_deg, a1_deg, rect: Rect, samples: int = 24) -> bool:
    """Does a door-swing sector (center, radius, ccw from a0 to a1) touch rect?"""
    a0, a1 = math.radians(a0_deg), math.radians(a1_deg)
    if a1 < a0:
        a1 += 2 * math.pi
    for i in range(samples + 1):
        a = a0 + (a1 - a0) * i / samples
        for f in (0.25, 0.5, 0.75, 1.0):
            if point_in_rect(cx + r * f * math.cos(a), cy + r * f * math.sin(a), rect):
                return True
    return False


def facing_gap(a: Rect, b: Rect, min_overlap: float = 0.0) -> float | None:
    """Gap of a real passage between two rects: they face each other (their
    projections overlap by more than min_overlap on the other axis). None if
    they only meet diagonally or overlap."""
    dx = max(b[0] - a[2], a[0] - b[2])
    dy = max(b[1] - a[3], a[1] - b[3])
    ox = min(a[2], b[2]) - max(a[0], b[0])
    oy = min(a[3], b[3]) - max(a[1], b[1])
    if dx > 0 and oy > min_overlap:
        return dx
    if dy > 0 and ox > min_overlap:
        return dy
    return None


# ---------------------------------------------------------------------------
# Polygons (oriented furniture boxes, rooms)
# ---------------------------------------------------------------------------

Poly = list  # [(x, y), ...] without repeating the first point


def obb(lx1, ly1, lx2, ly2, ix, iy, sx, sy, rot) -> Poly:
    """Block-local box (lx1..lx2, ly1..ly2) -> world polygon after scale (sx, sy),
    rotation rot (radians) and translation to insertion (ix, iy)."""
    c, s = math.cos(rot), math.sin(rot)
    pts = []
    for x, y in ((lx1, ly1), (lx2, ly1), (lx2, ly2), (lx1, ly2)):
        x, y = x * sx, y * sy
        pts.append((ix + x * c - y * s, iy + x * s + y * c))
    if sx * sy < 0:  # mirrored: keep CCW order
        pts.reverse()
    return pts


def poly_area(p: Poly) -> float:
    return abs(sum(p[i][0] * p[(i + 1) % len(p)][1] - p[(i + 1) % len(p)][0] * p[i][1] for i in range(len(p)))) / 2


def poly_centroid(p: Poly):
    return (sum(x for x, _ in p) / len(p), sum(y for _, y in p) / len(p))


def poly_bbox(p: Poly) -> Rect:
    xs, ys = [q[0] for q in p], [q[1] for q in p]
    return (min(xs), min(ys), max(xs), max(ys))


def point_in_poly(x, y, p: Poly) -> bool:
    inside = False
    n = len(p)
    for i in range(n):
        x1, y1 = p[i]
        x2, y2 = p[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            xi = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < xi:
                inside = not inside
    return inside


def poly_edges(p: Poly):
    return [(p[i][0], p[i][1], p[(i + 1) % len(p)][0], p[(i + 1) % len(p)][1]) for i in range(len(p))]


def shrink_poly(p: Poly, d: float) -> Poly:
    """Shrink a convex polygon towards its centroid by distance ~d."""
    cx, cy = poly_centroid(p)
    out = []
    for x, y in p:
        vx, vy = x - cx, y - cy
        L = math.hypot(vx, vy) or 1.0
        k = max(0.0, (L - d * 1.414) / L)
        out.append((cx + vx * k, cy + vy * k))
    return out


def polys_overlap(a: Poly, b: Poly) -> bool:
    if any(point_in_poly(x, y, b) for x, y in a) or any(point_in_poly(x, y, a) for x, y in b):
        return True
    return any(segs_intersect(e, f) for e in poly_edges(a) for f in poly_edges(b))


def seg_seg_dist(s: Seg, t: Seg) -> float:
    if segs_intersect(s, t):
        return 0.0
    return min(point_seg_dist(s[0], s[1], t), point_seg_dist(s[2], s[3], t),
               point_seg_dist(t[0], t[1], s), point_seg_dist(t[2], t[3], s))


def poly_dist(a: Poly, b: Poly) -> float:
    if polys_overlap(a, b):
        return 0.0
    return min(seg_seg_dist(e, f) for e in poly_edges(a) for f in poly_edges(b))


def seg_hits_poly(s: Seg, p: Poly) -> bool:
    if point_in_poly(s[0], s[1], p) or point_in_poly(s[2], s[3], p):
        return True
    return any(segs_intersect(s, e) for e in poly_edges(p))


def point_poly_dist(x, y, p: Poly) -> float:
    if point_in_poly(x, y, p):
        return 0.0
    return min(point_seg_dist(x, y, e) for e in poly_edges(p))


def facing_gap_poly(a: Poly, b: Poly, min_overlap: float) -> float | None:
    """Passage gap between two (possibly rotated) items: true distance, counted
    only when they face each other (bbox projections overlap)."""
    ra, rb = poly_bbox(a), poly_bbox(b)
    ox = min(ra[2], rb[2]) - max(ra[0], rb[0])
    oy = min(ra[3], rb[3]) - max(ra[1], rb[1])
    if ox > min_overlap or oy > min_overlap:
        d = poly_dist(a, b)
        return d if d > 0 else None
    return None


def largest_free_circle(room: Poly, obstacles: list, segs: list, step: float):
    """Best (x, y, radius) of a free circle inside room, avoiding obstacle
    polygons and wall segments, sampled on a grid."""
    x1, y1, x2, y2 = poly_bbox(room)
    best = (None, None, 0.0)
    edges = poly_edges(room) + list(segs)
    y = y1 + step / 2
    while y < y2:
        x = x1 + step / 2
        while x < x2:
            if point_in_poly(x, y, room):
                d = min(point_seg_dist(x, y, e) for e in edges) if edges else 1e9
                if d > best[2]:
                    for o in obstacles:
                        d = min(d, point_poly_dist(x, y, o))
                        if d <= best[2]:
                            break
                    if d > best[2]:
                        best = (x, y, d)
            x += step
        y += step
    return best


def grid_points_in_poly(p: Poly, spacing_x: float, spacing_y: float, margin: float):
    """Centered grid of points inside polygon, at least `margin` from its edges."""
    x1, y1, x2, y2 = poly_bbox(p)
    nx = max(1, int((x2 - x1 - 2 * margin) // spacing_x) + 1)
    ny = max(1, int((y2 - y1 - 2 * margin) // spacing_y) + 1)
    ox = (x1 + x2) / 2 - (nx - 1) * spacing_x / 2
    oy = (y1 + y2) / 2 - (ny - 1) * spacing_y / 2
    pts = []
    for i in range(nx):
        for j in range(ny):
            x, y = ox + i * spacing_x, oy + j * spacing_y
            if point_in_poly(x, y, p) and all(point_seg_dist(x, y, e) >= margin * 0.99 for e in poly_edges(p)):
                pts.append((x, y))
    return pts
