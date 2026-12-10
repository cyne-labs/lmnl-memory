"""End-to-end tests for the scripted demo and its seed command."""

import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_module(module, *args):
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )


def test_scripted_demo_passes_every_step(tmp_path):
    db = tmp_path / "demo-db"
    result = run_module(
        "demo.run_demo", "--db", str(db), "--pace", "0", "--no-color"
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output

    assert "CONTRADICTED" in result.stdout
    assert "SUPPORTED" in result.stdout
    assert "seen 5 times" in result.stdout
    for number in range(1, 10):
        assert f"STEP {number}" in result.stdout
    assert (
        "9. gate blocks stale Postgres reply, passes MySQL reply: PASS"
        in result.stdout
    )
    assert (
        "4. generated evidence stays an assumption, fabricated citation refused: PASS"
        in result.stdout
    )
    assert result.stdout.count("PASS") == 9
    assert "FAIL" not in result.stdout


def test_onboarding_demo_passes_every_step(tmp_path):
    db = tmp_path / "onboarding-db"
    result = run_module(
        "demo.run_onboarding", "--db", str(db), "--pace", "0", "--no-color"
    )
    output = result.stdout + result.stderr
    assert result.returncode == 0, output

    assert "CONTRADICTED" in result.stdout
    assert "SUPPORTED" in result.stdout
    assert "UNGROUNDED" in result.stdout
    assert "UNKNOWN" in result.stdout
    for number in range(1, 8):
        assert f"STEP {number}" in result.stdout
    assert "1. three doc-backed memories established: PASS" in result.stdout
    assert "2. observation recorded as established: PASS" in result.stdout
    assert "3. chat claim stays an assumption: PASS" in result.stdout
    assert "4. derived note grounded in the rate limit: PASS" in result.stdout
    assert "5. recall separates facts from assumptions: PASS" in result.stdout
    assert "6. SUPPORTED, CONTRADICTED, UNGROUNDED, UNKNOWN: PASS" in result.stdout
    assert "7. derived note explains its source: PASS" in result.stdout
    assert result.stdout.count("PASS") == 7
    assert "FAIL" not in result.stdout


def test_seed_reset_refuses_a_directory_not_ending_in_db(tmp_path):
    accidental = tmp_path / "important-data"
    accidental.mkdir()
    marker = accidental / "keep.txt"
    marker.write_text("do not delete", encoding="utf-8")

    result = run_module("demo.seed", "--db", str(accidental), "--reset")

    assert result.returncode != 0
    assert marker.exists()
    assert marker.read_text(encoding="utf-8") == "do not delete"
