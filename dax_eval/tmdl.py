"""Minimal zero-dependency TMDL folder reader for Power BI and Microsoft Fabric models."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

_QUOTED_OR_IDENT = r"(?:'([^']+)'|([A-Za-z_][A-Za-z0-9_ .-]*))"
_COL_RE = re.compile(r"^\s*column\s+(?:'([^']+)'|([^\s=]+))")
_MEAS_RE = re.compile(r"^\s*measure\s+(?:'([^']+)'|([^\s=]+))\s*=")
_TABLE_RE = re.compile(r"^\s*table\s+(?:'([^']+)'|(.+))$")
_FROM_RE = re.compile(r"^\s*fromColumn\s*:\s*(.+)$")
_TO_RE = re.compile(r"^\s*toColumn\s*:\s*(.+)$")
_INACTIVE_RE = re.compile(r"^\s*isActive\s*:\s*false\b", re.IGNORECASE)


def _clean_ref(raw: str) -> str:
    return raw.strip().strip('"')


def load_tmdl_schema(model_dir: Path) -> dict[str, Any]:
    """Read tables/*.tmdl and relationships.tmdl into a compact dax_eval schema dict."""
    root = Path(model_dir)
    tables_dir = root / "tables"
    if not tables_dir.is_dir():
        raise FileNotFoundError(f"Expected a tables/ folder inside TMDL directory: {root}")

    tables: dict[str, dict[str, list[str]]] = {}
    for tf in sorted(tables_dir.glob("*.tmdl")):
        table_name = tf.stem
        cols: list[str] = []
        measures: list[str] = []
        for line in tf.read_text(encoding="utf-8", errors="ignore").splitlines():
            mt = _TABLE_RE.match(line)
            if mt:
                table_name = (mt.group(1) or mt.group(2) or tf.stem).strip()
                continue
            mc = _COL_RE.match(line)
            if mc:
                col = (mc.group(1) or mc.group(2) or "").strip()
                if col and col not in cols:
                    cols.append(col)
                continue
            mm = _MEAS_RE.match(line)
            if mm:
                meas = (mm.group(1) or mm.group(2) or "").strip()
                if meas and meas not in measures:
                    measures.append(meas)
        tables[table_name] = {"columns": cols, "measures": measures}

    relationships: list[str] = []
    rel_file = root / "relationships.tmdl"
    if rel_file.is_file():
        cur_from = ""
        cur_to = ""
        cur_inactive = False

        def flush() -> None:
            if cur_from and cur_to:
                tag = "[INACTIVE]" if cur_inactive else "active"
                relationships.append(f"{cur_from} -> {cur_to} ({tag})")

        for line in rel_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped.startswith("relationship "):
                flush()
                cur_from, cur_to, cur_inactive = "", "", False
            elif _FROM_RE.match(line):
                cur_from = _clean_ref(_FROM_RE.match(line).group(1))
            elif _TO_RE.match(line):
                cur_to = _clean_ref(_TO_RE.match(line).group(1))
            elif _INACTIVE_RE.match(line):
                cur_inactive = True
        flush()

    return {
        "name": root.name,
        "tables": tables,
        "relationships": relationships,
    }
