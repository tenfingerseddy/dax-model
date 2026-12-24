from __future__ import annotations

import json
from pathlib import Path
import re

NB_PATH = Path(__file__).resolve().parent.parent / "notebooks" / "fabric_dax_specialist.ipynb"


def test_fabric_notebook_structure_and_hygiene() -> None:
    assert NB_PATH.is_file(), f"Missing Fabric notebook: {NB_PATH}"
    nb = json.loads(NB_PATH.read_text(encoding="utf-8"))
    assert nb["nbformat"] == 4
    cells = nb["cells"]
    assert len(cells) >= 10

    full_text = "\n".join("".join(c.get("source") or []) for c in cells)
    # Must configure 2 vCores and verify published 285.49 MB DAX-PLE SHA-256
    assert "%%configure -f" in full_text
    assert '"vCores": 2' in full_text
    assert "4b99dbac715d65a7b4e5e20e5a0c4710fa512d93b45bc4595d220b80bd4c9aa7" in full_text
    # Must include OneLake -> /tmp/dax_gguf symlink workaround, sempy live execution, and live repair
    assert "/tmp/dax_gguf" in full_text
    assert "sempy.fabric" in full_text
    assert "evaluate_dax" in full_text
    assert "fabric_notebook_proof_receipt.json" in full_text
    # Plain-English rule (zero em/en dashes) and zero private workspace/lakehouse GUIDs
    assert "\u2014" not in full_text
    assert "\u2013" not in full_text
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", full_text, re.I)
    assert "nexwave" not in full_text.lower()
