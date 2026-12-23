"""Dependency-graph context pruner for large multi-measure + DAX UDF semantic models.

Given a 100-measure + UDF TMDL repository and a task specification, extracts seed measures/UDFs
mentioned in the prompt (exact name matches + high-overlap lexical matches), then traverses both
upstream dependencies (what each seed calls) and downstream dependents (what calls each seed) so
small/medium open-weight models receive the exact blast-radius subgraph instead of 100 noisy measures.
"""

from __future__ import annotations

import re
from typing import Any

MEASURE_REF_RE = re.compile(r"(?<![A-Za-z0-9_'])\[([^\[\]]+)\]")
WORD_RE = re.compile(r"[a-z0-9]+")
STOPWORDS = frozenset({
    "the", "and", "for", "with", "from", "that", "this", "when", "only", "must", "should",
    "have", "does", "not", "all", "are", "was", "were", "into", "over", "under", "each",
    "per", "use", "using", "measure", "measures", "model", "table", "column", "return",
    "returns", "blank", "zero", "value", "values", "total", "totals", "fix", "bug", "check",
    "patch", "change", "changed", "keep", "baseline", "existing", "report", "slice", "slices",
})


def _tokens(text: str) -> set[str]:
    return {w for w in WORD_RE.findall(text.lower()) if len(w) >= 3 and w not in STOPWORDS}


def build_dependency_graph(
    measures: dict[str, str],
    functions: dict[str, str] | None = None,
) -> tuple[dict[str, set[str]], dict[str, set[str]], dict[str, set[str]]]:
    """Return (upstream_measures, downstream_measures, used_functions) adjacency maps."""
    m_names = set(measures.keys())
    f_names = set((functions or {}).keys())
    fn_res = {fn: re.compile(rf"\b{re.escape(fn)}\s*\(", re.IGNORECASE) for fn in f_names}

    upstream: dict[str, set[str]] = {m: set() for m in m_names}
    downstream: dict[str, set[str]] = {m: set() for m in m_names}
    used_fns: dict[str, set[str]] = {m: set() for m in m_names}

    for mname, expr in measures.items():
        text = str(expr or "")
        for ref in MEASURE_REF_RE.findall(text):
            ref_clean = ref.strip()
            if ref_clean in m_names and ref_clean != mname:
                upstream[mname].add(ref_clean)
                downstream[ref_clean].add(mname)
        for fn, pat in fn_res.items():
            if pat.search(text):
                used_fns[mname].add(fn)

    return upstream, downstream, used_fns


def prune_model_context(
    prompt: str,
    baseline_measures: dict[str, str],
    baseline_functions: dict[str, str] | None = None,
    *,
    max_measures: int = 35,
    min_catalog_size: int = 20,
) -> tuple[dict[str, str], dict[str, str]]:
    """Return (pruned_measures, pruned_functions) preserving the exact blast-radius DAG.

    Skips pruning when baseline_measures has fewer than `min_catalog_size` measures so small
    hand-curated multi-measure chains always pass through untouched.
    """
    fns = dict(baseline_functions or {})
    if len(baseline_measures) < min_catalog_size:
        return dict(baseline_measures), fns

    upstream, downstream, used_fns = build_dependency_graph(baseline_measures, fns)
    prompt_lower = prompt.lower()
    prompt_toks = _tokens(prompt)

    # 1. Exact seed matches: any measure name or UDF name explicitly referenced in the prompt
    seed_measures: set[str] = set()
    seed_fns: set[str] = set()

    for mname in baseline_measures:
        if f"[{mname.lower()}]" in prompt_lower or mname.lower() in prompt_lower:
            seed_measures.add(mname)

    for fname in fns:
        if re.search(rf"\b{re.escape(fname)}\b", prompt, re.IGNORECASE):
            seed_fns.add(fname)

    # Any measure calling a seeded UDF is also a direct seed!
    if seed_fns:
        for mname, m_fns in used_fns.items():
            if m_fns & seed_fns:
                seed_measures.add(mname)

    # 2. Lexical fallback seeds if prompt only describes symptoms without naming measures explicitly
    if len(seed_measures) < 4:
        scored: list[tuple[int, str]] = []
        for mname, expr in baseline_measures.items():
            m_toks = _tokens(mname) | _tokens(expr)
            overlap = len(prompt_toks & m_toks)
            if overlap > 0:
                scored.append((overlap, mname))
        scored.sort(key=lambda x: (-x[0], x[1]))
        for _, mname in scored[:8]:
            seed_measures.add(mname)

    # 3. Expand full upstream dependencies (transitive closure) + 1-hop downstream callers
    keep_measures: set[str] = set(seed_measures)
    frontier = list(seed_measures)
    while frontier:
        cur = frontier.pop()
        for up in upstream.get(cur, ()):
            if up not in keep_measures:
                keep_measures.add(up)
                frontier.append(up)

    # Add direct downstream dependents (blast radius) while respecting max_measures cap
    if len(keep_measures) < max_measures:
        down_candidates: list[tuple[int, str]] = []
        for m in list(keep_measures):
            for dn in downstream.get(m, ()):
                if dn not in keep_measures:
                    score = len(prompt_toks & _tokens(dn))
                    down_candidates.append((score, dn))
        down_candidates.sort(key=lambda x: (-x[0], x[1]))
        for _, dn in down_candidates:
            if len(keep_measures) >= max_measures:
                break
            keep_measures.add(dn)

    # 4. Collect all UDFs referenced by any kept measure (plus seeded UDFs + UDF-to-UDF calls)
    keep_fns: set[str] = set(seed_fns)
    for m in keep_measures:
        keep_fns.update(used_fns.get(m, ()))
    changed = True
    while changed:
        changed = False
        for fn in list(keep_fns):
            body = fns.get(fn, "")
            for other in fns:
                if other not in keep_fns and re.search(rf"\b{re.escape(other)}\s*\(", body, re.IGNORECASE):
                    keep_fns.add(other)
                    changed = True

    # Preserve original catalog order for clean prompt readability
    pruned_m = {k: v for k, v in baseline_measures.items() if k in keep_measures}
    pruned_f = {k: v for k, v in fns.items() if k in keep_fns}
    return pruned_m, pruned_f


_CATALOG_HDR_RE = re.compile(
    r"(?m)^##\s*(?:Enterprise\s+\d+-Measure\s+Catalog|Existing\s+Measures)[^\n]*\n"
)


def prune_schema_markdown(
    schema_text: str,
    prompt: str,
    *,
    keep_measures: set[str] | None = None,
    min_catalog_measures: int = 25,
) -> str:
    """Compact oversized measure-catalog sections in canonical schema markdown.

    Preserves all Tables, Columns, Relationships, Calculation Groups, and Model-Level DAX UDFs
    intact while replacing 50-100 measure catalog dumps with only the measures relevant to the
    task prompt, baseline subgraph, and Layer-1 core primitives.
    """
    m_hdr = _CATALOG_HDR_RE.search(schema_text)
    if not m_hdr:
        return schema_text

    rest = schema_text[m_hdr.end() :]
    m_next = re.search(r"(?m)^##\s+", rest)
    sec_end = m_hdr.end() + (m_next.start() if m_next else len(rest))
    catalog_body = schema_text[m_hdr.end() : sec_end]

    all_measures = [m.strip() for m in MEASURE_REF_RE.findall(catalog_body) if m.strip()]
    unique_ordered = list(dict.fromkeys(all_measures))
    if len(unique_ordered) < min_catalog_measures:
        return schema_text

    prompt_lower = (prompt or "").lower()
    prompt_toks = _tokens(prompt or "")
    extra_keep = {k.strip().lower() for k in (keep_measures or set()) if str(k).strip()}

    # Always keep Layer 1 core primitives (first line containing Layer 1) so foundational
    # measures like [Net Sales], [Gross Margin], [Order Count] are always visible.
    layer1_measures: set[str] = set()
    for line in catalog_body.splitlines():
        if re.search(r"\bLayer\s*1\b", line, re.IGNORECASE):
            layer1_measures.update(m.strip().lower() for m in MEASURE_REF_RE.findall(line))
            break

    kept: list[str] = []
    for mname in unique_ordered:
        ml = mname.lower()
        if (
            ml in extra_keep
            or ml in layer1_measures
            or f"[{ml}]" in prompt_lower
            or ml in prompt_lower
            or len(prompt_toks & _tokens(mname)) >= 2
        ):
            kept.append(mname)

    if len(kept) >= len(unique_ordered) - 5:
        return schema_text

    compact = (
        f"Catalog pruned to {len(kept)} of {len(unique_ordered)} relevant measures: "
        + ", ".join(f"`[{m}]`" for m in kept)
        + ".\n"
    )
    tail = "\n" + schema_text[sec_end:].lstrip("\n") if sec_end < len(schema_text) else ""
    return schema_text[: m_hdr.end()] + "\n" + compact + tail
