"""Estimate drafting effort from sheet and drawing content, independent of CAD timestamps."""
from __future__ import annotations

from collections import Counter
import math

from .drawing_time import format_duration

# Relative setup and review effort, not an industry time standard. Model units
# (e.g. lengths of parts or roads) and file byte counts are not paper sizes.
_SIZES = {"A4": (210, 297), "A3": (297, 420), "A2": (420, 594),
          "A1": (594, 841), "A0": (841, 1189)}
_SETUP = {"A4": 10, "A3": 15, "A2": 25, "A1": 40, "A0": 60, "unknown": 15}
_BORDERS = {"FRAME", "BORDER", "图框", "图框线"}
_DETAIL = ("HATCH", "SPLINE", "ELLIPSE", "3DSOLID", "REGION", "TOLERANCE",
           "LEADER", "MLEADER", "MULTILEADER", "TABLE", "ACAD_TABLE")
_VIEW_TITLES = {
    "主视图", "俯视图", "左视图", "右视图", "仰视图", "后视图", "轴测图",
    "front view", "top view", "left view", "right view", "bottom view", "rear view", "isometric view",
}


def _page(width, height) -> str:
    w, h = sorted((width, height))
    if not math.isfinite(h) or not math.isfinite(w) or w <= 1 or h > 100_000:
        return "unknown"
    for size, (a, b) in _SIZES.items():
        if abs(w - a) <= 2 and abs(h - b) <= 2:
            return size
    return f"{w:g}x{h:g}mm"


def _model_frames(doc) -> list[str]:
    """Read closed borders on frame layers in mm, never arbitrary part extents."""
    if doc.units != 4:
        return []
    frames, lines = {}, []

    def consider(x0, y0, x1, y1):
        w, h = x1 - x0, y1 - y0
        if 100 <= min(w, h) and max(w, h) <= 2400:
            frames[x0, y0, x1, y1] = _page(w, h)

    for e in doc.modelspace():
        if e.dxf.layer.upper() not in _BORDERS:
            continue
        kind = e.dxftype()
        if kind == "LINE":
            lines.append(e)
            continue
        if (kind not in ("LWPOLYLINE", "POLYLINE") or len(e) not in (4, 5)
                or (kind == "POLYLINE" and not e.is_2d_polyline) or e.has_arc):
            continue
        vertices = e.vertices_in_wcs() if kind == "LWPOLYLINE" else e.points_in_wcs()
        points = [(round(p.x, 5), round(p.y, 5)) for p in vertices]
        if len(points) == 5 and points[-1] == points[0]:
            points.pop()
        elif len(points) != 4 or not e.is_closed:
            continue
        xs, ys = {x for x, _ in points}, {y for _, y in points}
        if len(xs) != 2 or len(ys) != 2 or len(set(points)) != 4:
            continue
        if any(x != x2 and y != y2 for (x, y), (x2, y2) in zip(points, points[1:] + points[:1])):
            continue
        consider(min(xs), min(ys), max(xs), max(ys))
    if lines:
        from .cad_cn import _border_rectangles
        for rect in _border_rectangles(lines):
            consider(*rect)
    # Exclude title tables and inner margins. Limit pairwise comparisons on
    # drawings with very large grids to avoid excessive work during export.
    if len(frames) > 256:
        return [s for s in frames.values() if s in _SIZES]
    return [s for (a, b, c, d), s in frames.items()
            if not any(x <= a and y <= b and u >= c and v >= d and (x, y, u, v) != (a, b, c, d)
                       for x, y, u, v in frames)]


def _pages(doc) -> tuple[list[str], int, str]:
    from .rendering.vector_scene import resolve_layout_paper_setup_mm

    sizes = []
    views = 0
    source = "layout"
    for space in doc.layouts:
        if space.name.lower() == "model":
            continue
        # Ignore empty Layout1 and its overall paper viewport.
        content = False
        for entity in space:
            if entity.dxftype() != "VIEWPORT":
                content = True
            elif (entity.dxf.get("id", 0) > 1 and entity.dxf.get("status", 0) > 0
                  and not entity.dxf.get("flags", 0) & 0x20000
                  and all(entity.dxf.get(key, 0) > 1e-6 for key in ("width", "height", "view_height"))):
                views += 1
                content = True
        if not content:
            continue
        sheet = space.dxf_layout.dxf
        if (sheet.get("plot_paper_units", 1) != 2 and sheet.get("paper_width", 0) > 1
                and sheet.get("paper_height", 0) > 1):
            sizes.append(_page(sheet.paper_width, sheet.paper_height))
        else:
            sizes.append("unknown")
    if not sizes:
        paper = resolve_layout_paper_setup_mm(doc, doc.modelspace().name)
        if paper:
            source = "model_sheet"
            sizes.append(_page(paper["sheet_width_mm"], paper["sheet_height_mm"]))
        else:
            sizes = _model_frames(doc)
            source = "model_frame" if sizes else "unknown"
        # Named projections may occupy model space without any viewports.
        titles = {e.dxf.get("text", "").strip().casefold() for e in doc.modelspace()
                  if e.dxftype() in ("TEXT", "MTEXT") and e.dxf.layer.upper() not in _BORDERS}
        views = len(titles & _VIEW_TITLES)
    return sizes or ["unknown"], max(views, len(sizes), 1), source


def _setup_minutes(size: str) -> float:
    if size in _SETUP:
        return _SETUP[size]
    w, h = map(float, size.removesuffix("mm").split("x"))
    return max(10, min(120, 15 * math.sqrt(w * h / (297 * 420))))


def _estimate(sizes, *, geometry, dimensions, details, views, notes=0,
              changes=None, incomplete=False, source="specified") -> dict:
    # A dense set of repeated features is cheaper per object than its first few
    # examples. All weights are deterministic and counts are never multiplied by
    # the plotted scale or by the number of block references.
    def workload(n):
        return n if n <= 100 else 100 + 20 * (math.sqrt(n) - 10)

    setup = sum(_setup_minutes(size) for size in sizes)
    detail_work = (0.30 * workload(geometry) + 1.6 * workload(dimensions)
                   + 2.4 * workload(details) + 0.35 * workload(notes)
                   + 7 * max(0, views - 1))
    minutes = setup + detail_work
    if changes is not None:
        # A revision budgets a bounded review of the existing drawing plus
        # the requested operations, not a full redraw of all its contents.
        minutes = min(30, 0.15 * minutes) + 6 * workload(changes) + 5
    middle = max(10, int(5 * math.ceil(minutes / 5)))
    uncertain = incomplete or "unknown" in sizes
    low = max(5, int(5 * math.floor(middle * (0.6 if uncertain else 0.75) / 5)))
    high = int(5 * math.ceil(middle * (1.6 if uncertain else 1.3) / 5))
    tier = "简单" if detail_work < 20 else "常规" if detail_work < 65 else "复杂" if detail_work < 160 else "高复杂度"
    return {
        "kind": "estimate", "scope": "revision" if changes is not None else "drawing",
        "estimated_minutes": middle, "estimated_duration": format_duration(middle * 60),
        "range_minutes": [low, high], "complexity": tier,
        "sheet_sizes": dict(sorted(Counter(sizes).items())), "sheet_source": source,
        "inputs": {"views": views, "geometry": geometry, "dimensions": dimensions,
                   "details": details, "notes": notes, "revision_operations": changes},
        "incomplete_inputs": uncertain,
    }


def plan_from_counts(*, sheet: str, views: int = 1, geometry: int = 0,
                     dimensions: int = 0, details: int = 0) -> dict:
    """Preflight a proposed sheet using known design counts without creating a file."""
    if sheet not in _SIZES:
        raise ValueError("图幅须在 A0 到 A4 之间")
    for value in (views, geometry, dimensions, details):
        if type(value) is not int or not 0 <= value <= 10_000_000:
            raise ValueError("图纸工作量须为 0 至 10000000 的整数")
    if views < 1:
        raise ValueError("视图数须大于零")
    return _estimate([sheet], geometry=geometry, views=views, dimensions=dimensions,
                     details=details, incomplete=not (geometry or dimensions or details))


def drawing_plan(doc, *, native=None, sheet=None, views=None, changes=None) -> dict:
    """Inspect a document in memory, without saving it or modifying time headers."""
    if native is None:
        from .inspection.native_editability import inspect_native_editability
        native = inspect_native_editability(doc)
    counts = native["native_entity_counts"]
    sizes, detected_views, source = _pages(doc)
    if sheet in _SIZES:
        sizes = [sheet]
        source = "specified"
    return _estimate(
        sizes, geometry=native["native_geometry_count"], views=views or detected_views,
        dimensions=native["native_dimensions"]["count"], changes=changes,
        details=sum(counts.get(k, 0) for k in _DETAIL),
        notes=sum(counts.get(k, 0) for k in ("TEXT", "MTEXT", "ATTRIB")),
        source=source, incomplete=bool(native["findings"]) or (
            source == "model_frame" and any(s not in _SIZES for s in sizes)),
    )


def combined_plan(by_sheet: dict[str, dict]) -> dict | None:
    """Total the latest result for each drawing number, without re-rounding work."""
    plans = list(by_sheet.values())
    if not plans:
        return None
    if len(plans) == 1:
        return plans[0]
    sizes = Counter()
    for plan in plans:
        sizes.update(plan["sheet_sizes"])
    minutes = sum(p["estimated_minutes"] for p in plans)
    inputs = {key: sum(p["inputs"][key] for p in plans)
              for key in ("geometry", "views", "details", "dimensions", "notes")}
    levels = ("简单", "常规", "复杂", "高复杂度")
    return {
        "kind": "estimate", "scope": "drawing_set", "drawing_count": len(plans),
        "estimated_minutes": minutes, "estimated_duration": format_duration(minutes * 60),
        "range_minutes": [sum(p["range_minutes"][i] for p in plans) for i in range(2)],
        "complexity": max((p["complexity"] for p in plans), key=levels.index),
        "sheet_sizes": dict(sorted(sizes.items())), "sheet_source": "individual_drawings",
        "inputs": {**inputs, "revision_operations": None},
        "incomplete_inputs": any(p["incomplete_inputs"] for p in plans),
    }


def plan_summary(plan: dict) -> str:
    size = "、".join(f"{'图幅待定' if s == 'unknown' else s} × {n}" for s, n in plan["sheet_sizes"].items())
    scope = {"revision": "局部修订", "drawing_set": "整套制图"}.get(plan["scope"], "制图")
    low, high = plan["range_minutes"]
    if plan.get("sheet_source") == "model_frame":
        size = "按模型图框估算 " + size
    return (f"{scope}预估工时 {plan['estimated_minutes']} 分钟（参考 {low}–{high} 分钟），"
            f"{size}，图面{plan['complexity']}。仅供排期，实际编辑记录单独保留。")
