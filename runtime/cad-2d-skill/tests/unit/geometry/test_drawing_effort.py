"""A plan is a read-only estimate, not an edit log or a time-header override."""
import json

import ezdxf
import pytest

from cad_skill_core import cli
from cad_skill_core.delivery_copy import delivery_copy
from cad_skill_core.drawing_effort import drawing_plan, plan_from_counts
from cad_skill_core.drawing_time import drawing_time
from cad_skill_core.drawing_time_io import read_times
from cad_skill_core.dxf_metadata import save_dxf
from cad_skill_core.inspection.unified_acceptance import run_unified_acceptance


def test_size_complexity_and_difficulty_are_independent():
    sizes = [plan_from_counts(sheet=f"A{i}", geometry=20) for i in range(4, -1, -1)]
    assert all(a["estimated_minutes"] < b["estimated_minutes"] for a, b in zip(sizes, sizes[1:]))
    assert all(p["complexity"] == "简单" for p in sizes)
    base = plan_from_counts(sheet="A3", geometry=5)
    for inputs in ({"geometry": 80}, {"geometry": 5, "views": 4},
                   {"geometry": 5, "dimensions": 12}, {"geometry": 5, "details": 15}):
        assert plan_from_counts(sheet="A3", **inputs)["estimated_minutes"] > base["estimated_minutes"]
    dense = plan_from_counts(sheet="A3", views=6, geometry=450, dimensions=90, details=11)
    assert dense["complexity"] != base["complexity"]
    assert dense["range_minutes"][0] < dense["estimated_minutes"] < dense["range_minutes"][1]


def test_model_units_and_empty_layout_do_not_invent_a_sheet_size():
    doc = ezdxf.new("R2018", units=4)
    poly = doc.modelspace().add_lwpolyline([(0, 0), (420, 0), (420, 297), (0, 297)], close=True)
    assert drawing_plan(doc)["sheet_sizes"] == {"unknown": 1}
    doc.layers.add("图框")
    poly.dxf.layer = "图框"
    assert drawing_plan(doc)["sheet_sizes"] == {"A3": 1}
    doc.units = 1
    assert drawing_plan(doc)["sheet_sizes"] == {"unknown": 1}


def test_multiple_populated_layouts_and_sheet_rotation():
    doc = ezdxf.new("R2018", units=4)
    doc.modelspace().add_circle((0, 0), 100000)
    for idx, size in enumerate([(297, 210), (594, 841), (420, 297)]):
        space = doc.layouts.new(f"Sheet-{idx}")
        space.page_setup(size=size)
        space.add_line((10, 5), (12, 17))
    plan = drawing_plan(doc)
    assert plan["sheet_sizes"] == {"A4": 1, "A1": 1, "A3": 1}
    assert plan["inputs"]["views"] == 3
    assert plan["estimated_minutes"] > drawing_plan(doc, changes=1)["estimated_minutes"]


def test_alternate_modelspace_borders_and_coincident_duplicates():
    doc = ezdxf.new("R2018", units=4)
    space = doc.modelspace()
    attr = {"layer": "BORDER"}
    rect = [(0, 0), (420, 0), (420, 297), (0, 297)]
    space.add_lwpolyline([*rect, rect[0]], dxfattribs=attr)
    space.add_polyline2d(rect, close=True, dxfattribs=attr)
    space.add_lwpolyline([(x, y+500) for x, y in rect], dxfattribs=attr)  # open
    for a, b in zip(rect, rect[1:] + rect[:1]):
        space.add_line((a[0]+500, a[1]), (b[0]+500, b[1]), dxfattribs=attr)
    assert drawing_plan(doc)["sheet_sizes"] == {"A3": 2}


def test_custom_frame_excludes_inner_borders_and_part_extents():
    doc = ezdxf.new("R2018", units=4)
    for w, h, layer in [(250, 146, "图框"), (240, 136, "图框"), (420, 297, "粗实线"), (50, 30, "图框")]:
        doc.modelspace().add_lwpolyline([(0, 0), (w, 0), (w, h), (0, h)], close=True, dxfattribs={"layer": layer})
    plan = drawing_plan(doc)
    assert plan["sheet_source"] == "model_frame" and plan["sheet_sizes"] == {"146x250mm": 1}
    assert plan["incomplete_inputs"]


def test_geometry_markers_repeat_blocks_and_view_titles():
    doc = ezdxf.new("R2018", units=4)
    doc.ezdxf_metadata()["CAD_SKILL_MODEL_SHEET_MM_V1"] = "297x420"
    block = doc.blocks.new("PART")
    block.add_circle((0, 0), 5)
    block.add_linear_dim(base=(0, 3), p1=(0, 0), p2=(20, 0)).render()
    doc.blocks.new("UNUSED").add_line((0, 0), (2000, 3000))
    model = doc.modelspace()
    model.add_blockref("PART", (10, 20))
    model.add_blockref("PART", (120, 20))
    for label in ("主视图", "俯视图", "左视图", "说明见主视图", "主视图"):
        model.add_text(label)
    plan = drawing_plan(doc)
    assert plan["sheet_sizes"] == {"A3": 1}
    assert plan["inputs"]["geometry"] == 1
    assert plan["inputs"]["dimensions"] == 1
    assert plan["inputs"]["views"] == 3
    assert not plan["incomplete_inputs"]


def test_read_only_file_estimate_matches_copy_and_acceptance(tmp_path, capsys):
    doc = ezdxf.new("R2018", units=4)
    doc.modelspace().add_line((0, 0), (80, 0))
    doc.ezdxf_metadata()["CAD_SKILL_MODEL_SHEET_MM_V1"] = "420x297"
    source = tmp_path / "核对.dxf"
    with drawing_time(drawing_duration="7分42秒", created_at="2025-03-02 10:00:00+08:00"):
        save_dxf(doc, source)
    original = source.read_bytes()
    previous = read_times(source)
    assert cli.main(["plan-time", str(source), "--json"]) == 0
    result = json.loads(capsys.readouterr().out)["drawing_time_plan"]
    assert result["kind"] == "estimate" and "duration_seconds" not in result
    assert list(tmp_path.iterdir()) == [source]
    assert delivery_copy(source)["drawing_time_plan"] == result
    acceptance = run_unified_acceptance(source, tier="light", driver_preference="opensource", run_native_delivery=False)
    assert acceptance["drawing_time_plan"] == result
    assert "预估工时" in acceptance["markdown_summary"]
    copied = delivery_copy(source, tmp_path / "delivery")
    assert copied["drawing_time_plan"] == result
    assert previous == read_times(tmp_path / "delivery" / source.name)
    assert read_times(source).duration_seconds == 462 and source.read_bytes() == original


def test_cli_preflight_plans_before_creating_a_drawing(capsys):
    args = ["plan-time", "--sheet", "a3", "--views", "3", "--geometry", "80", "--dimensions", "12", "--details", "2"]
    assert cli.main(args + ["--json"]) == 0
    obj = json.loads(capsys.readouterr().out)["drawing_time_plan"]
    assert obj["sheet_sizes"] == {"A3": 1} and obj["inputs"]["dimensions"] == 12
    assert cli.main(args) == 0
    assert "预估工时" in capsys.readouterr().out


def test_file_plan_does_not_require_copy_support(tmp_path, capsys):
    doc = ezdxf.new("R2018", units=4)
    doc.modelspace().add_circle((10, 5), 2)
    path = tmp_path / "二进制.DXF"
    doc.saveas(path, fmt="bin")
    before = path.read_bytes()
    assert cli.main(["plan-time", str(path), "--json"]) == 0
    plan = json.loads(capsys.readouterr().out)["drawing_time_plan"]
    assert plan["inputs"]["geometry"] == 1
    assert path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


def test_file_plan_uses_read_only_libredwg_conversion(tmp_path, capsys, monkeypatch):
    from cad_skill_core.cad_drivers import native_ops

    source = tmp_path / "原图.dwg"
    before = b"AC1027" + bytes(128)
    source.write_bytes(before)

    def convert(path, folder, *, libredwg_only):
        assert libredwg_only and path != source and path.read_bytes() == before
        folder.mkdir()
        dxf = folder / "converted.dxf"
        doc = ezdxf.new("R2018", units=4)
        doc.modelspace().add_circle((0, 0), 2)
        doc.saveas(dxf)
        return {"status": "succeeded", "dxf_path": str(dxf)}

    monkeypatch.setattr(native_ops, "convert_dwg_to_dxf_verified", convert)
    assert cli.main(["plan-time", str(source), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["drawing_time_plan"]["inputs"]["geometry"] == 1
    assert source.read_bytes() == before and list(tmp_path.iterdir()) == [source]


def test_off_viewports_do_not_count_as_views_or_sheets():
    doc = ezdxf.new("R2018", units=4)
    doc.ezdxf_metadata()["CAD_SKILL_MODEL_SHEET_MM_V1"] = "420x297"
    layout = doc.layouts.new("Unused")
    layout.page_setup(size=(841, 1189))
    for i, (status, flags) in enumerate([(-1, 0), (0, 0), (1, 0x20000)]):
        vp = layout.add_viewport((25, 30), (40, 40), (0, 0), 10)
        vp.dxf.id, vp.dxf.status, vp.dxf.flags = i + 2, status, flags
    assert drawing_plan(doc)["sheet_sizes"] == {"A3": 1}
    vp.dxf.flags = 0
    plan = drawing_plan(doc)
    assert plan["sheet_sizes"] == {"A0": 1} and plan["inputs"]["views"] == 1


@pytest.mark.parametrize("args", [[], ["--sheet", "A3", "--views", "0"],
                                  ["--sheet", "A2", "--dimensions", "-5"],
                                  ["file.dxf", "--geometry", "2"], ["missing.dxf"]])
def test_invalid_plan_fails_without_prompt_or_output(args, capsys):
    assert cli.main(["plan-time", *args, "--json"]) == 2
    assert json.loads(capsys.readouterr().err)["status"] == "error"
