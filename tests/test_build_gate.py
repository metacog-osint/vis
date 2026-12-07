"""build.yml's gate: tools/build_gate.py against stubbed jobs JSON, and the gate's wiring in build.yml."""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import build_gate as bg  # noqa: E402

T = "2026-12-07T16:04:58Z"


def job(name, steps, conclusion="success"):
    return {"name": name, "conclusion": conclusion,
            "steps": [{"name": n, "conclusion": c, "completed_at": T} for n, c in steps]}


def test_deploy_success_counts_even_when_job_failed():
    doc = {"jobs": [job("gate", [("check", "skipped")]),
                    job("build", [(bg.STEP, "success"), ("Private archive (history, forecasts and site, to tic-archive)",
                                                          "failure")], conclusion="failure")]}
    assert bg.deployed_at(doc) == T


def test_no_deploy_no_time():
    assert bg.deployed_at({"jobs": [job("build", [(bg.STEP, "failure")], "failure")]}) is None
    assert bg.deployed_at({"jobs": [job("build", [(bg.STEP, "skipped")], "success")]}) is None
    assert bg.deployed_at({"jobs": [job("build", [("Tests", "failure")], "failure")]}) is None
    assert bg.deployed_at({"jobs": [job("gate", [(bg.STEP, "success")])]}) is None
    assert bg.deployed_at({}) is None


def test_cli_prints_time_or_nothing():
    run = lambda doc: subprocess.run([sys.executable, str(ROOT / "tools" / "build_gate.py")], input=doc,
                                     capture_output=True, text=True, check=True).stdout.strip()
    assert run(json.dumps({"jobs": [job("build", [(bg.STEP, "success")])]})) == T
    assert run(json.dumps({"jobs": []})) == ""
    assert run("not json") == ""


def test_workflow_wiring():
    wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
    gate = wf[wf.index("  gate:"):wf.index("  build:")]
    assert "status=completed" in gate and "status=success" not in gate
    assert "tools/build_gate.py" in gate
    assert re.search(r"- name: " + re.escape(bg.STEP) + r"\n", wf), "deploy step name changed: update tools/build_gate.py"
    assert "python tests/test_build_gate.py" in wf
    tests = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
    assert "python tests/test_build_gate.py" in tests


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("test_build_gate: ok")
