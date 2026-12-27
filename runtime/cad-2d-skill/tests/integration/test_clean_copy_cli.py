"""End-to-end delivery-copy tests using only synthetic, text-format DXF files."""

from hashlib import sha256
import json
from pathlib import Path
import re

import ezdxf
import pytest

from cad_skill_core.cli import main


WRITERS = {"CREATED_BY_EZDXF", "WRITTEN_BY_EZDXF"}
DATE_VALUES = re.compile(rb"(?m)^\$TD(?:U?CREATE|U?UPDATE|INDWG)\r?\n *40\r?\n[^\r\n]+")


@pytest.fixture(autouse=True)
def offline_only(monkeypatch):
    monkeypatch.setenv("CAD_ALLOW_NATIVE", "0")
    monkeypatch.setenv("CAD_DISABLE_USER_TOOLS", "1")


def _snapshot(folder):
    return {
        p.relative_to(folder): (p.stat().st_mtime_ns, p.read_bytes())
        for p in folder.rglob("*") if p.is_file()
    }


def _source(tmp_path, version="R2018"):
    folder = tmp_path / "内部资料"
    folder.mkdir()
    source = folder / "零件 01.dxf"
    doc = ezdxf.new(version)
    doc.header["$TDINDWG"] = 0.375
    doc.header["$TDCREATE"] = 2457234.25
    doc.modelspace().add_circle((5, 10), 3)
    doc.modelspace().add_text("WRITTEN_BY_EZDXF", height=2)
    if version == "R12":
        doc.ezdxf_metadata()["PROJECT"] = "fixture-12"
    else:
        doc.header["$LASTSAVEDBY"] = "ezdxf"
        doc.ezdxf_metadata()["工程名称"] = "主轴箱改型"
        doc.ezdxf_metadata()["CAD_SKILL_MODEL_SHEET_MM_V1"] = "420x297"
        doc.layers.add("标注线", color=3)
        dim = doc.modelspace().add_linear_dim(
            base=(0, -5), p1=(0, 0), p2=(36, 0), dxfattribs={"layer": "标注线"}
        )
        dim.render()
    doc.saveas(source)
    # These belong to the internal project, not to the exported drawing.
    (folder / "task-meta.json").write_bytes(b'{"status":"completed"}\n')
    source.with_suffix(".journal.json").write_bytes(b'{"inferred":false}\n')
    (folder / "delivery-evidence.json").write_bytes(b'{"status":"passed"}\n')
    (folder / "history.log").write_bytes(b"internal job history\n")
    return source


def _run(capsys, source, *options):
    assert main(["clean-copy", str(source), *map(str, options), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "passed"
    assert report["source_sha256"] == sha256(source.read_bytes()).hexdigest()
    for name in ("writer_fields_detected", "removed", "writer_fields_remaining"):
        assert isinstance(report[name], list)
    return report


def _copy(capsys, source, folder):
    report = _run(capsys, source, "--out", folder)
    assert report["mode"] == "copy"
    output = folder / source.name
    assert list(folder.iterdir()) == [output]
    assert output.is_file() and not output.samefile(source)
    assert Path(report["output_path"]).resolve() == output.resolve()
    assert report["output_sha256"] == sha256(output.read_bytes()).hexdigest()
    assert report["byte_identical"] is (output.read_bytes() == source.read_bytes())
    assert report["writer_fields_remaining"] == []
    return output, report


def test_check_only_reports_fields_without_creating_or_modifying_files(tmp_path, capsys):
    source = _source(tmp_path)
    before = _snapshot(tmp_path)
    report = _run(capsys, source, "--check-only")
    assert report["mode"] == "check"
    assert report["removed"] == []
    assert WRITERS | {"$LASTSAVEDBY"} <= set(report["writer_fields_detected"])
    assert set(report["writer_fields_remaining"]) == set(report["writer_fields_detected"])
    assert _snapshot(tmp_path) == before
    assert list(tmp_path.iterdir()) == [source.parent]


@pytest.mark.parametrize("version", ["R12", "R2018"])
def test_copy_preserves_dates_authored_content_and_private_records(tmp_path, capsys, version):
    source = _source(tmp_path, version)
    before = _snapshot(source.parent)
    output, report = _copy(capsys, source, tmp_path / "客户副本")
    assert report["byte_identical"] is False
    assert WRITERS <= set(report["writer_fields_detected"])
    assert set(report["removed"]) == set(report["writer_fields_detected"])
    # Compare dates in the file, not ezdxf's in-memory TDCREATE after reading.
    original_dates = DATE_VALUES.findall(before[Path(source.name)][1])
    assert original_dates and DATE_VALUES.findall(output.read_bytes()) == original_dates
    doc = ezdxf.readfile(output)
    assert doc.modelspace().query("CIRCLE").first.dxf.radius == pytest.approx(3)
    assert doc.modelspace().query("TEXT").first.dxf.text == "WRITTEN_BY_EZDXF"
    properties = doc.ezdxf_metadata()
    assert all(key not in properties for key in WRITERS)
    if version == "R12":
        assert properties["PROJECT"] == "fixture-12"
    else:
        assert "$LASTSAVEDBY" in report["removed"]
        assert doc.header.get("$LASTSAVEDBY", "") == ""
        assert properties["工程名称"] == "主轴箱改型"
        assert properties["CAD_SKILL_MODEL_SHEET_MM_V1"] == "420x297"
        dimension = doc.modelspace().query("DIMENSION").first
        assert dimension.get_measurement() == pytest.approx(36)
        assert dimension.dxf.layer == "标注线"
    assert _snapshot(source.parent) == before


def test_clean_drawing_stays_byte_identical_on_new_copy(tmp_path, capsys):
    source = _source(tmp_path)
    first, _ = _copy(capsys, source, tmp_path / "副本一")
    before = _snapshot(first.parent)
    check = _run(capsys, first, "--check-only")
    assert check["writer_fields_detected"] == check["writer_fields_remaining"] == []
    second, report = _copy(capsys, first, tmp_path / "副本二")
    assert report["writer_fields_detected"] == report["removed"] == []
    assert report["byte_identical"] is True
    assert second.read_bytes() == before[Path(first.name)][1]
    assert _snapshot(first.parent) == before


@pytest.mark.parametrize("destination", ["empty", "occupied", "source_folder", "regular_file"])
def test_existing_destination_is_never_reused(tmp_path, destination):
    source = _source(tmp_path)
    out = tmp_path / "已存在"
    if destination == "source_folder":
        out = source.parent
    elif destination == "regular_file":
        out.write_bytes(b"not a directory")
    else:
        out.mkdir()
        if destination == "occupied":
            (out / source.name).write_bytes(b"customer's previous drawing")
    before = _snapshot(tmp_path)
    assert main(["clean-copy", str(source), "--out", str(out), "--json"]) == 2
    assert out.exists()
    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize("kind", ["plain_text", "binary", "wrong_extension"])
def test_invalid_input_cannot_publish_a_drawing(tmp_path, kind):
    source = _source(tmp_path)
    if kind == "plain_text":
        source.write_bytes(b"This is not a DXF even if it mentions CREATED_BY_EZDXF.\n")
    elif kind == "binary":
        source.write_bytes(b"AutoCAD Binary DXF\r\n\x1a\x00invalid")
    else:
        # A valid DXF with a non-drawing extension must not be accepted either.
        source = source.rename(source.with_suffix(".txt"))
    before = _snapshot(tmp_path)
    out = tmp_path / "无效输入"
    assert main(["clean-copy", str(source), "--out", str(out), "--json"]) == 2
    assert not out.exists()
    assert _snapshot(tmp_path) == before
