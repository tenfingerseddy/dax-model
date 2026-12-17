"""Minimal zero-dependency TMDL folder reader for Power BI and Microsoft Fabric models."""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

_QUOTED = r"'((?:[^']|'')+)'"
_COL_RE = re.compile(rf"^\s*column\s+(?:{_QUOTED}|([^\s=]+))")
_MEAS_RE = re.compile(rf"^(\s*)(measure|calculationItem)\s+(?:{_QUOTED}|([^\s=]+))\s*=(.*)$")
_TABLE_RE = re.compile(rf"^\s*table\s+(?:{_QUOTED}|(.+))$")
_FROM_RE = re.compile(r"^\s*fromColumn\s*:\s*(.+)$")
_TO_RE = re.compile(r"^\s*toColumn\s*:\s*(.+)$")
_INACTIVE_RE = re.compile(r"^\s*isActive\s*:\s*false\b", re.IGNORECASE)
_BOTH_DIR_RE = re.compile(r"^\s*crossFilteringBehavior\s*:\s*bothDirections\b", re.IGNORECASE)
_META_PROP_RE = re.compile(
    r"^(?:formatString|formatStringExpression|displayFolder|lineageTag|isHidden|description|dataCategory|annotation|changedProperty|ordinal)\s*[:=]",
    re.IGNORECASE,
)


def _unescape_tmdl_name(quoted: str | None, plain: str | None, fallback: str = "") -> str:
    if quoted is not None:
        return quoted.replace("''", "'").strip()
    if plain is not None:
        return plain.strip()
    return fallback


def _clean_ref(raw: str) -> str:
    return raw.strip().strip('"')


def _indent_width(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip(" "))


def resolve_tmdl_root(model_dir: Path) -> Path:
    """Accept either a TMDL definition folder or a parent *.SemanticModel PBIP folder."""
    root = Path(model_dir)
    if (root / "tables").is_dir():
        return root
    if (root / "definition" / "tables").is_dir():
        return root / "definition"
    raise FileNotFoundError(
        f"Expected a tables/ or definition/tables/ folder inside TMDL directory: {root}"
    )


def extract_tmdl_measures(
    tmdl_text: str,
    default_table: str,
    source_file: str = "",
) -> tuple[str, list[str], list[dict[str, Any]]]:
    """Parse one .tmdl table file into (table_name, columns, measures_with_dax_and_line)."""
    lines = tmdl_text.splitlines()
    table_name = default_table
    cols: list[str] = []
    measures: list[dict[str, Any]] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if line.lstrip().startswith("///"):
            i += 1
            continue
        mt = _TABLE_RE.match(line)
        if mt:
            table_name = _unescape_tmdl_name(mt.group(1), mt.group(2), default_table)
            i += 1
            continue

        mc = _COL_RE.match(line)
        if mc:
            col = _unescape_tmdl_name(mc.group(1), mc.group(2))
            if col and col not in cols:
                cols.append(col)
            i += 1
            continue

        mm = _MEAS_RE.match(line)
        if mm:
            start_line = i + 1
            base_indent = _indent_width(line)
            raw_kind = mm.group(2)
            kind = "calculation_item" if raw_kind == "calculationItem" else "measure"
            mname = _unescape_tmdl_name(mm.group(3), mm.group(4))
            rhs = mm.group(5).strip()
            expr_lines: list[str] = []

            if rhs == "```":
                i += 1
                while i < n and lines[i].strip() != "```":
                    expr_lines.append(lines[i].strip())
                    i += 1
                if i < n and lines[i].strip() == "```":
                    i += 1
            elif rhs:
                expr_lines.append(rhs)
                i += 1
            else:
                i += 1
                while i < n:
                    nxt = lines[i]
                    stripped = nxt.strip()
                    if not stripped:
                        i += 1
                        continue
                    if _indent_width(nxt) <= base_indent:
                        break
                    if _META_PROP_RE.match(stripped):
                        break
                    expr_lines.append(stripped)
                    i += 1

            dax = "\n".join(expr_lines).strip()
            if mname:
                measures.append({
                    "table": table_name,
                    "name": mname,
                    "kind": kind,
                    "dax": dax,
                    "file": source_file,
                    "line": start_line,
                })
            continue

        i += 1

    return table_name, cols, measures


def load_tmdl_measures(model_dir: Path) -> list[dict[str, Any]]:
    """Extract every measure (table, name, dax, file, line) across all tables/*.tmdl files."""
    root = resolve_tmdl_root(model_dir)
    tables_dir = root / "tables"
    out: list[dict[str, Any]] = []
    for tf in sorted(tables_dir.glob("*.tmdl")):
        rel = str(tf.relative_to(root).as_posix())
        _, _, measures = extract_tmdl_measures(
            tf.read_text(encoding="utf-8", errors="ignore"),
            tf.stem,
            source_file=rel,
        )
        out.extend(measures)
    return out


def load_tmdl_schema(model_dir: Path) -> dict[str, Any]:
    """Read tables/*.tmdl and relationships.tmdl into a compact dax_eval schema dict."""
    root = resolve_tmdl_root(model_dir)
    tables_dir = root / "tables"
    model_name = root.parent.name if root.name == "definition" else root.name

    tables: dict[str, dict[str, list[str]]] = {}
    for tf in sorted(tables_dir.glob("*.tmdl")):
        table_name, cols, measures = extract_tmdl_measures(
            tf.read_text(encoding="utf-8", errors="ignore"), tf.stem
        )
        tables[table_name] = {
            "columns": cols,
            "measures": [m["name"] for m in measures if m.get("kind") != "calculation_item"],
        }

    relationships: list[str] = []
    rel_file = root / "relationships.tmdl"
    if rel_file.is_file():
        cur_from = ""
        cur_to = ""
        cur_inactive = False
        cur_both = False

        def flush() -> None:
            if cur_from and cur_to:
                tags = ["[INACTIVE]" if cur_inactive else "active"]
                if cur_both:
                    tags.append("BOTH")
                relationships.append(f"{cur_from} -> {cur_to} ({', '.join(tags)})")

        for line in rel_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if stripped.startswith("relationship "):
                flush()
                cur_from, cur_to, cur_inactive, cur_both = "", "", False, False
            elif _FROM_RE.match(line):
                cur_from = _clean_ref(_FROM_RE.match(line).group(1))
            elif _TO_RE.match(line):
                cur_to = _clean_ref(_TO_RE.match(line).group(1))
            elif _INACTIVE_RE.match(line):
                cur_inactive = True
            elif _BOTH_DIR_RE.match(line):
                cur_both = True
        flush()

    return {
        "name": model_name,
        "tables": tables,
        "relationships": relationships,
    }
