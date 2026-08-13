"""Contract checks for the repeatable real-sidecar erasure verifier."""

from pathlib import Path

SCRIPT = (
    Path(__file__).parents[1] / "scripts" / "verify_mempalace_erasure.py"
).read_text(encoding="utf-8")


def test_verifier_is_isolated_and_uses_real_bridge_delete():
    assert "TemporaryDirectory" in SCRIPT
    assert '"operation": "capabilities"' in SCRIPT
    assert '"operation": "erase"' in SCRIPT
    assert "create=False" in SCRIPT
    assert ".mempalace" not in SCRIPT.replace(".mempalace-venv", "")


def test_verifier_receipt_contains_no_record_body_or_local_palace_path():
    receipt_block = SCRIPT.split("receipt = {", 1)[1].split("}", 1)[0]
    assert "palace" not in receipt_block
    assert "temporary erasure verification record" not in receipt_block
    assert '"source_file"' not in receipt_block
    for key in ("status", "backend", "result_code", "deleted", "remaining"):
        assert f'"{key}"' in receipt_block
