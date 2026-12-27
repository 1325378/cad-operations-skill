"""Checks for native dimensions, safe measurements, and default DXF export."""
from __future__ import annotations

import ezdxf
from ezdxf.math import Vec3
import pytest

from cad_skill_core.delivery_copy import delivery_copy
from cad_skill_core.dimension_labels import dimension_summary, use_measured_text
from cad_skill_core.dxf_metadata import save_dxf
from cad_skill_core.inspection.sheet_integrity import inspect_sheet_integrity
from cad_skill_core.writer_copy import clean_dxf_bytes


def drawing():
    doc = ezdxf.new("R2018", units=4)
    style = doc.dimstyles.get("Standard")
    style.dxf.dimdec = 2
    style.dxf.dimzin = 8
    style.dxf.dimdsep = 46
    return doc


def create(doc, kind, raw, factor=1.0):
    ms = doc.modelspace()
    doc.dimstyles.get("Standard").dxf.dimlfac = factor
    if kind == 0:
        dim = ms.add_linear_dim(base=(0, 22), p1=(0, 0), p2=(20, 0), text=raw)
    elif kind == 1:
        dim = ms.add_aligned_dim((0, 0), (12, 16), 3, text=raw)
    elif kind == 3:
        dim = ms.add_diameter_dim(center=(0, 0), radius=10, angle=45, text=raw)
    else:
        dim = ms.add_radius_dim(center=(0, 0), radius=20, angle=45, text=raw)
    dim.render()
    return dim.dimension


def printed(dim):
    text, = dim.get_geometry_block().query("TEXT MTEXT")
    return text.dxf.text.replace("%%c", "⌀")


@pytest.mark.parametrize("kind,raw,factor,expected", [
    (0, "20", 1, "<>"), (1, "20", 1, "<>"), (0, "⌀20", 1, "⌀<>"),
    (0, "40", 2, "<>"), (3, "⌀20", 1, "<>"), (3, "6×⌀20", 1, "6×<>"),
    (4, "R20", 1, "<>"), (4, "R40", 2, "<>"),
])
def test_generated_native_value_survives_regeneration(tmp_path, kind, raw, factor, expected):
    doc = drawing()
    dim = create(doc, kind, raw, factor)
    assert use_measured_text(dim)
    assert dim.dxf.text == expected
    assert not use_measured_text(dim)
    dim.override().render()
    assert printed(dim) == raw
    path = tmp_path / "drawing.dxf"
    save_dxf(doc, path)
    assert clean_dxf_bytes(path.read_bytes())[1] == ()
    reopened = ezdxf.readfile(path)
    item, = reopened.modelspace().query("DIMENSION")
    assert printed(item) == raw and item.dxf.text == expected
    assert dimension_summary(reopened)["measured"] == 1
    assert not inspect_sheet_integrity(reopened)[0]


@pytest.mark.parametrize("kind,text", [
    (0, "20±0.1"), (0, "21"), (0, "20.00"), (0, "约20"), (0, "R20"),
    (3, "Φ20"), (3, "Ø20"), (3, "20"), (4, "20"), (0, " "),
])
def test_intentional_or_unconfirmed_override_is_not_replaced(kind, text):
    doc = drawing()
    dim = create(doc, kind, text)
    assert not use_measured_text(dim) and dim.dxf.text == text
    stats = dimension_summary(doc)
    assert stats["count"] == 1 and stats["measured"] == 0
    assert stats["suppressed" if text == " " else "overridden"] == 1


def test_existing_file_copy_does_not_unlock_original_labels(tmp_path):
    doc = drawing()
    create(doc, 0, "20")
    src = tmp_path / "existing.dxf"
    doc.saveas(src)
    data = src.read_bytes()
    result = delivery_copy(src, tmp_path / "copy")
    out = ezdxf.readfile(result["output_path"])
    assert out.modelspace().query("DIMENSION").first.dxf.text == "20"
    assert result["native_dimensions"]["overridden"] == 1
    assert src.read_bytes() == data


def test_measured_label_follows_definition_points_not_unverified_geometry():
    doc = drawing()
    line = doc.modelspace().add_line((0, 0), (20, 0))
    dim = create(doc, 0, "20")
    assert use_measured_text(dim)
    line.dxf.end = (30, 0)
    assert dim.get_measurement() == pytest.approx(20)
    dim.dxf.defpoint3 = Vec3(30, 0)
    dim.override().render()
    assert dim.get_measurement() == pytest.approx(30) and printed(dim) == "30"
    assert dimension_summary(doc)["geometry_association"] == "not_verified"


def test_stale_display_is_not_unlocked():
    dim = create(drawing(), 0, "20")
    dim.get_geometry_block().query("MTEXT").first.text = "22"
    assert not use_measured_text(dim)
    assert dim.dxf.text == "20" and printed(dim) == "22"


@pytest.mark.parametrize("kind", [0, 1, 3, 4])
def test_generated_measurement_cache_is_geometry_not_scaled_or_literal_text(tmp_path, kind):
    from cad_skill_core.cad_cn import _save_generated

    doc = drawing()
    doc.layers.add("标注线")
    dim = create(doc, kind, "<>", 2)
    dim.dxf.layer = "标注线"
    dim.dxf.actual_measurement = 0.0
    fixed = create(doc, 0, "待复核", 2)
    fixed.dxf.layer = "标注线"
    other = create(doc, 0, "<>", 2)
    path = tmp_path / "new.dxf"
    _save_generated(doc, path)
    reopened = ezdxf.readfile(path)
    measured, preserved, untouched = reopened.modelspace().query("DIMENSION")
    assert measured.dxf.get("actual_measurement") == pytest.approx(20)
    assert measured.get_measurement() * measured.override().get("dimlfac") == pytest.approx(40)
    assert not preserved.dxf.hasattr("actual_measurement") and preserved.dxf.text == "待复核"
    assert not untouched.dxf.hasattr("actual_measurement")


def test_layout_counts_and_block_definition_counts_do_not_double_count_display_geometry():
    doc = drawing()
    block = doc.blocks.new("嵌套标注")
    block.add_linear_dim(base=(0, 12), p1=(0, 0), p2=(9, 0)).render()
    doc.modelspace().add_blockref(block.name, (0, 0))
    doc.modelspace().add_blockref(block.name, (80, 0))
    doc.layout().add_linear_dim(base=(0, 6), p1=(0, 0), p2=(8, 0)).render()
    doc.blocks.new("未插入").add_linear_dim(base=(0, 2), p1=(0, 0), p2=(4, 0)).render()
    doc.modelspace().add_text("30")
    doc.modelspace().add_line((0, 0), (30, 0))
    stats = dimension_summary(doc)
    assert stats["top_level"] == 1 and stats["in_blocks"] == 1
    assert stats["types"] == {"linear": 2} and stats["count"] == stats["measured"] == 2


def test_writer_cannot_reintroduce_fields_after_finalization(tmp_path, monkeypatch):
    doc = drawing()
    write = doc.saveas
    def broken(path):
        write(path)
        ezdxf.new("R2018").saveas(path)
    monkeypatch.setattr(doc, "saveas", broken)
    with pytest.raises(ValueError, match="自动写入字段"):
        save_dxf(doc, tmp_path / "staged.dxf")
