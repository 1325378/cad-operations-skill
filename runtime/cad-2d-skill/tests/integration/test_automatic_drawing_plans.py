"""Specialty generators must report effort automatically without a second CLI step."""
import json

import pytest

from cad_skill_core.cli import main


@pytest.mark.parametrize("command", ["generate-sld", "generate-pavement"])
def test_generator_emits_effort_in_report_and_cli(command, tmp_path, capsys):
    dest = tmp_path / command
    assert main([command, "--out", str(dest), "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    audit = json.loads((dest / "audit.json").read_text(encoding="utf8"))
    plan = report["drawing_time_plan"]
    assert plan == audit["drawing_time_plan"]
    assert plan["kind"] == "estimate" and plan["estimated_minutes"] > 0
    assert plan["inputs"]["geometry"] > 0
