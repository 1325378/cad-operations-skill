"""Protect authored DXF content when preparing a separate client copy."""

from io import StringIO
import re

import ezdxf
import pytest

from cad_skill_core.writer_copy import clean_dxf_bytes


CREATED = "CREATED_BY_EZDXF"
WRITTEN = "WRITTEN_BY_EZDXF"


def _dump(doc) -> bytes:
    stream = StringIO()
    doc.write(stream)
    return stream.getvalue().encode(doc.output_encoding)


def _read(data: bytes):
    # All R12 fixtures below use plain ASCII. Modern samples include UTF-8.
    return ezdxf.read(StringIO(data.decode("utf-8"), newline=None))


def _clean(raw: bytes):
    result, removed = clean_dxf_bytes(raw)
    assert {CREATED, WRITTEN} <= set(removed)
    assert clean_dxf_bytes(result) == (result, ())
    return result, removed


@pytest.mark.parametrize("link_code", [350, 360])
def test_writer_properties_and_values_are_removed_from_modern_dictionary(link_code):
    doc = ezdxf.new("R2018")
    doc.header["$LASTSAVEDBY"] = "ezdxf"
    raw = _dump(doc)
    # Both pointer forms occur in ASCII DXF, including DWG round trips.
    raw, number = re.subn(
        rb"((?:CREATED|WRITTEN)_BY_EZDXF\n)3[56]0\n",
        lambda m: m[1] + f"{link_code}\n".encode(),
        raw,
    )
    assert number == 2
    stamps = [doc.ezdxf_metadata()[key].encode() for key in (CREATED, WRITTEN)]
    assert all(stamp in raw for stamp in stamps)
    result, removed = _clean(raw)
    assert "$LASTSAVEDBY" in removed
    assert all(stamp not in result for stamp in stamps)
    assert not any(key.encode() in result for key in (CREATED, WRITTEN))
    reopened = _read(result)
    assert reopened.header.get("$LASTSAVEDBY", "") == ""
    assert not reopened.audit().errors


def test_dates_and_existing_author_are_preserved_on_crlf_files():
    doc = ezdxf.new("R2018")
    doc.header["$LASTSAVEDBY"] = "王工"
    doc.header["$TDCREATE"] = 2456789.0
    doc.header["$TDUCREATE"] = 2456789.25
    doc.header["$TDINDWG"] = 0.125
    raw = _dump(doc).replace(b"\n", b"\r\n")
    result, removed = _clean(raw)
    assert "$LASTSAVEDBY" not in removed
    assert _read(result).header["$LASTSAVEDBY"] == "王工"
    # The reader initializes some dates, so compare the serialized values.
    dates = re.compile(rb"(?m)^\$TD(?:U?CREATE|U?UPDATE|INDWG)\r\n *40\r\n[^\r\n]+\r\n")
    assert len(dates.findall(raw)) == 5
    assert dates.findall(result) == dates.findall(raw)


def test_layout_settings_project_properties_and_unrelated_dictionary_survive():
    doc = ezdxf.new("R2018")
    meta = doc.ezdxf_metadata()
    meta["PROJECT"] = "电机改造"
    meta["CAD_SKILL_MODEL_SHEET_MM_V1"] = "420x297"
    other = doc.rootdict.add_new_dict("CUSTOM_PROJECT")
    other.set_or_add_dict_var(CREATED, "customer value")
    result, _ = _clean(_dump(doc))
    reopened = _read(result)
    saved = reopened.ezdxf_metadata()
    assert CREATED not in saved and WRITTEN not in saved
    assert saved["PROJECT"] == "电机改造"
    assert saved["CAD_SKILL_MODEL_SHEET_MM_V1"] == "420x297"
    assert reopened.rootdict["CUSTOM_PROJECT"][CREATED].dxf.value == "customer value"


def test_visible_text_and_native_dimensions_remain_editable():
    doc = ezdxf.new("R2018")
    doc.layers.add("标注线", color=3)
    doc.dimstyles.add("公差尺寸", dxfattribs={"dimdec": 3, "dimclrd": 256})
    model = doc.modelspace()
    model.add_text(WRITTEN)
    dim = model.add_linear_dim(
        base=(0, -5), p1=(0, 0), p2=(35, 0), dimstyle="公差尺寸", dxfattribs={"layer": "标注线"}
    )
    dim.render()
    raw = _dump(doc)
    result, _ = _clean(raw)
    for section in (b"BLOCKS", b"ENTITIES"):
        content = raw.split(b"\n" + section + b"\n", 1)[1].split(b"\nENDSEC\n", 1)[0]
        assert content in result
    reopened = _read(result)
    assert reopened.modelspace().query("TEXT").first.dxf.text == WRITTEN
    saved = reopened.modelspace().query("DIMENSION").first
    assert saved.dxf.handle == dim.dimension.dxf.handle
    assert saved.get_measurement() == pytest.approx(35)
    assert saved.dxf.layer == "标注线"
    assert saved.dxf.dimstyle == "公差尺寸"
    style = reopened.dimstyles.get("公差尺寸")
    assert (style.dxf.dimdec, style.dxf.dimclrd) == (3, 256)


@pytest.mark.parametrize("upgrade", [False, True])
def test_legacy_model_properties_survive_separately_from_entity_xdata(upgrade):
    doc = ezdxf.new("R12")
    doc.ezdxf_metadata()["PROJECT"] = "MECH-03"
    edge = doc.modelspace().add_line((0, 0), (20, 15))
    edge.set_xdata("EZDXF", [(1000, CREATED), (1000, "line property")])
    raw = _dump(doc)
    if upgrade:
        imported = _read(raw)
        imported.dxfversion = ezdxf.DXF2010
        raw = _dump(imported)
    result, _ = _clean(raw)
    reopened = _read(result)
    block = reopened.modelspace().block_record.block
    assert [tag.value for tag in block.get_xdata("EZDXF")] == ["PROJECT", "MECH-03"]
    assert "EZDXF" in reopened.appids
    edge = reopened.modelspace().query("LINE").first
    assert [tag.value for tag in edge.get_xdata("EZDXF")] == [CREATED, "line property"]
    if upgrade:
        meta = reopened.ezdxf_metadata()
        assert WRITTEN not in meta and CREATED not in meta


def test_r12_without_custom_properties_drops_only_the_writer_xdata():
    doc = ezdxf.new("R12")
    doc.appids.add("WORKSHOP")
    model_block = doc.modelspace().block_record.block
    model_block.set_xdata("WORKSHOP", [(1000, "fixture 7")])
    result, _ = _clean(_dump(doc))
    block = _read(result).modelspace().block_record.block
    assert not block.has_xdata("EZDXF")
    assert block.get_xdata("WORKSHOP")[0].value == "fixture 7"


def test_shared_dictionary_variable_cannot_be_deleted():
    doc = ezdxf.new("R2018")
    meta = doc.rootdict["EZDXF_META"]
    meta["PROJECT"] = meta[CREATED]
    with pytest.raises(ValueError):
        clean_dxf_bytes(_dump(doc))


@pytest.mark.parametrize("child", [True, False])
def test_dictionary_or_property_with_incorrect_owner_is_rejected(child):
    doc = ezdxf.new("R2018")
    meta = doc.rootdict["EZDXF_META"]
    entry = meta[CREATED] if child else meta
    entry.dxf.owner = "ABCDEF"
    raw = _dump(doc)
    assert b"\n330\nABCDEF\n" in raw
    with pytest.raises(ValueError):
        clean_dxf_bytes(raw)


def test_malformed_legacy_key_value_pairs_are_not_guessed():
    raw = _dump(ezdxf.new("R12"))
    malformed, count = re.subn(rb"(1000\nWRITTEN_BY_EZDXF\n)1000\n[^\n]*\n", rb"\1", raw)
    assert count == 1
    with pytest.raises(ValueError):
        clean_dxf_bytes(malformed)


def test_binary_dxf_is_not_treated_as_an_ascii_copy():
    with pytest.raises(ValueError):
        clean_dxf_bytes(b"AutoCAD Binary DXF\r\n\x1a\x00")
