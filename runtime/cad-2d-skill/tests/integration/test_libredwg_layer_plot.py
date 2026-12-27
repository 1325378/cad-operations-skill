"""Exercise actual DWG files with the bundled converter. Desktop CAD is never started."""
from hashlib import sha256
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import ezdxf
import pytest

from cad_skill_core.cad_drivers import native_ops, vector_pdf_delivery as plots


@pytest.fixture
def libredwg_tools(monkeypatch):
    from ezdxf.addons import odafc

    if sys.platform != "win32" or sys.maxsize < 2**32:
        pytest.skip("LibreDWG 0.15 Win64 regression")
    writer = native_ops._find_libredwg_cli("dxf2dwg")
    reader = native_ops._find_libredwg_cli("dwg2dxf")
    from cad_skill_core.cad_drivers._libredwg_plot import _BUNDLE, supported

    if not writer or not reader or reader.parent != writer.parent:
        pytest.skip("LibreDWG 0.15 Win64 converter unavailable")
    for name, digest in _BUNDLE.items():
        member = writer.parent / name
        if not member.is_file() or sha256(member.read_bytes()).hexdigest() != digest:
            pytest.skip("This LibreDWG installation does not match the pinned release")
    assert supported(writer)
    monkeypatch.setattr(native_ops, "execute_native_cad_job",
                        lambda *a, **kw: SimpleNamespace(status="unavailable", driver_id=None))
    monkeypatch.setattr(odafc, "is_installed", lambda: False)
    monkeypatch.setattr(plots, "_LIBREDWG_ROUNDTRIP_CACHE", {})
    return reader


def _sample(tmp_path):
    doc = ezdxf.new("R2018")
    doc.units = 4
    doc.layers.add("辅助线", color=4, plot=False, lineweight=25)
    doc.layers.get("辅助线").lock()
    doc.layers.add("VP-NoPlot", color=5, plot=False, lineweight=18)
    doc.layers.add("成图", color=7, plot=True, lineweight=25)
    m = doc.modelspace()
    m.add_line((0, 0), (100, 70), dxfattribs={"layer": "成图"})
    m.add_text("板厚 ±0.1", height=3.5, dxfattribs={"insert": (8, 50), "layer": "成图"})
    m.add_text("不应打印", height=3.5, dxfattribs={"insert": (10, 60), "layer": "辅助线"})
    m.add_circle((50, 45), 12, dxfattribs={"layer": "VP-NoPlot"})
    path = tmp_path / "layer-test.dxf"
    doc.saveas(path)
    return path


def _recheck(reader, drawing, folder):
    assert drawing.read_bytes()[:6] == b"AC1032"
    dest = folder / "independent.dxf"
    assert not dest.exists()
    subprocess.run([str(reader), "-o", str(dest), str(drawing)], check=True, timeout=45, cwd=folder,
                   env=native_ops._minimal_cli_tool_env(folder, reader), capture_output=True)
    from cad_skill_core.writer_copy import clean_dxf_bytes
    assert clean_dxf_bytes(dest.read_bytes())[1] == ()
    doc = ezdxf.readfile(dest)
    assert not doc.audit().has_errors
    assert not doc.layers.get("辅助线").dxf.plot
    assert doc.layers.get("辅助线").is_locked()
    assert doc.layers.get("辅助线").dxf.lineweight == 25
    assert not doc.layers.get("VP-NoPlot").dxf.plot
    assert doc.layers.get("成图").dxf.plot
    assert {e.dxf.text for e in doc.modelspace().query("TEXT")} == {"板厚 ±0.1", "不应打印"}
    assert len(doc.modelspace().query("CIRCLE")) == 1


def test_verified_dwg_keeps_nonplot_layers(tmp_path, libredwg_tools):
    src = _sample(tmp_path)
    original = src.read_bytes()
    dst = tmp_path / "dwg"
    result = native_ops.convert_dxf_to_dwg_verified(src, dst)
    assert result["status"] == "succeeded", result
    assert result["driver_id"] == "libredwg" and result["roundtrip_verified"]
    _recheck(libredwg_tools, Path(result["dwg_path"]), dst)
    assert src.read_bytes() == original


def test_delivery_keeps_nonplot_geometry_but_omits_it_from_print(tmp_path, libredwg_tools):
    from pypdf import PdfReader

    src = _sample(tmp_path)
    initial = src.read_bytes()
    for tag in ("cold", "repeat"):
        out = tmp_path / tag
        result = plots.run_opensource_vector_delivery_verification(src, out)
        assert result["status"] == "passed", result["checks"]
        checks = result["checks"]
        assert checks["dwg_reopen_audit"]["conversion_reused"] is (tag == "repeat")
        assert checks["dwg_reopen_audit"]["writer_fields_remaining"] == []
        assert checks["dwg_reopen_audit"]["native_dimensions"]["count"] == 0
        assert checks["dxf_readback_equivalence"]["layer_state_check"]["changes"] == []
        assert checks["pdf_independent_replot_compare"]["status"] == "passed"
        _recheck(libredwg_tools, out / "layer-test.dwg", out)
        text = PdfReader(out / "layer-test.pdf").pages[0].extract_text()
        assert "板厚" in text and "不应打印" not in text
        assert initial == src.read_bytes()


def test_no_implicit_reuse_of_unchecked_delivery(tmp_path, libredwg_tools):
    from copy import deepcopy
    from cad_skill_core.cad_drivers.delivery_evidence import verify_delivery_evidence_freshness

    src = _sample(tmp_path)
    result = plots.run_opensource_vector_delivery_verification(src, tmp_path / "issued")
    def check(receipt):
        return verify_delivery_evidence_freshness(receipt, allowed_roots=[tmp_path])
    assert check(result)["status"] == "passed"
    old = deepcopy(result)
    reopened = old["checks"]["dwg_reopen_audit"]
    del reopened["writer_fields_remaining"]
    assert check(old)["status"] == "pending_confirmation"
    assert "writer_fields_remaining" in check(old)["missing_evidence"]
    reopened["writer_fields_remaining"] = ["WRITTEN_BY_EZDXF"]
    assert check(old)["status"] == "failed"
    assert check(result)["status"] == "passed"


@pytest.mark.parametrize("custom", [False, True])
def test_delivery_copy_existing_dwg_with_and_without_user_metadata(tmp_path, libredwg_tools, custom):
    from cad_skill_core.delivery_copy import delivery_copy, _read_dwg

    doc = ezdxf.new("R2018")
    doc.units = 4
    doc.layers.add("粗实线", color=7)
    doc.layers.add("标注线", color=3)
    model = doc.modelspace()
    model.add_line((0, 0), (20, 0), dxfattribs={"layer": "粗实线", "color": 256})
    if custom:
        model.add_text("CREATED_BY_EZDXF 工件", height=1.5)
        model.add_linear_dim(base=(0, 10), p1=(0, 0), p2=(20, 0), dxfattribs={"layer": "标注线"}).render()
        doc.ezdxf_metadata()["PROJECT"] = "冷却水"
        doc.ezdxf_metadata()["CAD_SKILL_MODEL_SHEET_MM_V1"] = "A4"
    source = tmp_path / "source.dxf"
    doc.saveas(source)
    writer = libredwg_tools.with_name("dxf2dwg.exe")
    original = tmp_path / "before.dwg"
    # Simulate a previous export that predates the shared delivery policy.
    subprocess.run([str(writer), "-o", original.name, source.name], check=True, timeout=45,
                   cwd=tmp_path, env=native_ops._minimal_cli_tool_env(tmp_path, writer), capture_output=True)
    snapshot = original.read_bytes()
    old = _read_dwg(original)
    out = tmp_path / "新交付"
    result = delivery_copy(original, out)
    assert result["native_dimensions"]["count"] == int(custom)
    assert result["native_dimensions"]["measured"] == int(custom)
    assert {"CREATED_BY_EZDXF", "WRITTEN_BY_EZDXF"} <= set(result["removed"])
    assert not result["byte_identical"] and not result["writer_fields_remaining"]
    assert original.read_bytes() == snapshot
    copy = out / original.name
    assert list(out.iterdir()) == [copy]
    new = _read_dwg(copy)
    assert new["HEADER"] == old["HEADER"]
    assert not new["SummaryInfo"]["LASTSAVEDBY"]
    if custom:
        assert {o["strvalue"] for o in new["OBJECTS"] if o.get("object") == "DICTIONARYVAR"} >= {"冷却水", "A4"}
        assert any(o.get("entity") == "DIMENSION_LINEAR" for o in new["OBJECTS"])
    repeated = delivery_copy(copy, tmp_path / "again")
    assert repeated["byte_identical"] and not repeated["removed"]
    assert Path(repeated["output_path"]).read_bytes() == copy.read_bytes()


def test_stale_delivery_cache_with_writer_fields_is_rebuilt(tmp_path, libredwg_tools):
    import zlib

    source = _sample(tmp_path)
    first = plots.run_opensource_vector_delivery_verification(source, tmp_path / "first")
    assert first["status"] == "passed"
    cached, = plots._LIBREDWG_ROUNDTRIP_CACHE.values()
    stale = tmp_path / "stale.dxf"
    stale.write_bytes(zlib.decompress(cached["rb_dxf_zlib"]))
    ezdxf.readfile(stale).saveas(stale)
    cached.update(rb_dxf_zlib=zlib.compress(stale.read_bytes()), rb_sha256=sha256(stale.read_bytes()).hexdigest())
    out = tmp_path / "rebuilt"
    rebuilt = plots.run_opensource_vector_delivery_verification(source, out)
    assert rebuilt["status"] == "passed", rebuilt["checks"]
    assert not rebuilt["checks"]["dwg_reopen_audit"]["conversion_reused"]
    _recheck(libredwg_tools, out / "layer-test.dwg", out)


def test_delivery_writer_reintroduced_fields_cannot_be_published(tmp_path, monkeypatch, libredwg_tools):
    source = _sample(tmp_path)
    real = subprocess.run

    def drift(args, *a, **kw):
        result = real(args, *a, **kw)
        if str(args[0]) == str(libredwg_tools):
            readback = Path(args[args.index("-o") + 1])
            ezdxf.readfile(readback).saveas(readback)
        return result

    monkeypatch.setattr(subprocess, "run", drift)
    result = plots.run_opensource_vector_delivery_verification(source, tmp_path / "rejected")
    assert result["status"] == "failed"
    assert "自动写入字段" in str(result["checks"])
    assert not (tmp_path / "rejected" / "layer-test.dwg").exists()
    assert not plots._LIBREDWG_ROUNDTRIP_CACHE


def test_nonplot_layer_drift_after_writer_is_rejected(tmp_path, monkeypatch, libredwg_tools):
    src = _sample(tmp_path)
    real = subprocess.run

    def drift(args, *a, **kw):
        result = real(args, *a, **kw)
        if str(args[0]) == str(libredwg_tools):
            readback = Path(args[args.index("-o") + 1])
            d = ezdxf.readfile(readback)
            d.layers.get("辅助线").dxf.plot = 1
            d.saveas(readback)
        return result

    monkeypatch.setattr(subprocess, "run", drift)
    result = plots.run_opensource_vector_delivery_verification(src, tmp_path / "rejected")
    assert result["status"] == "failed"
    check = result["checks"]["dxf_readback_equivalence"]
    assert "ROUNDTRIP_LAYER_STATE_CHANGED" in check["summary"]
    assert not (tmp_path / "rejected" / "layer-test.dwg").exists()
    assert not plots._LIBREDWG_ROUNDTRIP_CACHE


def test_nonplot_worker_error_prevents_publication(tmp_path, monkeypatch, libredwg_tools):
    src = _sample(tmp_path)
    real = subprocess.run

    def reject_worker(args, *a, **kw):
        if "-I" in args and any(str(x).endswith("_libredwg_plot.py") for x in args):
            return subprocess.CompletedProcess(args, 1)
        return real(args, *a, **kw)

    monkeypatch.setattr(subprocess, "run", reject_worker)
    result = plots.run_opensource_vector_delivery_verification(src, tmp_path / "worker-failed")
    assert result["status"] == "failed"
    assert not (tmp_path / "worker-failed" / "layer-test.dwg").exists()
    assert not plots._LIBREDWG_ROUNDTRIP_CACHE
