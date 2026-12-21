"""Community open DAX model registry, validator, submission generator, and LEADERBOARD.md renderer.

Usage:
  python3 -m dax_eval.leaderboard validate
  python3 -m dax_eval.leaderboard render --write
  python3 -m dax_eval.leaderboard submit run.json --id my-model-7b --model-name "My DAX 7B" ...
"""

from __future__ import annotations

import argparse
from datetime import date
import json
from pathlib import Path
import re
from typing import Any

from dax_eval.hard_runner import wilson_ci_95

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_ENTRIES_DIR = REPO_ROOT / "leaderboard" / "entries"
DEFAULT_LEADERBOARD_MD = REPO_ROOT / "LEADERBOARD.md"

VALID_ARTIFACT_TYPES = ("standalone", "lora", "base", "api")
VALID_SIZE_CLASSES = ("edge", "workstation", "flagship", "frontier")
VALID_VERIFICATIONS = ("certified_maintainer", "community_submitted")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{1,79}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

SIZE_CLASS_LABELS = {
    "edge": "Edge and laptop (<= 4B total)",
    "workstation": "Workstation (4B to 16B total)",
    "flagship": "Flagship (> 16B total)",
    "frontier": "Frontier / API reference",
}


def infer_size_class(params_total_b: float | None, artifact_type: str) -> str:
    """Derive the canonical leaderboard size bucket from total parameters and artifact type."""
    if artifact_type == "api" or params_total_b is None:
        return "frontier"
    if params_total_b <= 4.5:
        return "edge"
    if params_total_b <= 16.5:
        return "workstation"
    return "flagship"


def _check_pct(errors: list[str], field: str, val: Any, upper: float = 100.0) -> None:
    if val is None:
        return
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        errors.append(f"scores.{field} must be a number or null")
    elif val < 0 or val > upper:
        errors.append(f"scores.{field} must be between 0 and {upper} (got {val})")


def validate_entry(entry: dict[str, Any], expected_slug: str | None = None) -> list[str]:
    """Validate one leaderboard entry dictionary and return a list of error strings."""
    errors: list[str] = []
    if not isinstance(entry, dict):
        return ["entry root must be a JSON object"]

    entry_id = entry.get("id")
    if not isinstance(entry_id, str) or not SLUG_RE.match(entry_id):
        errors.append("id must match ^[a-z0-9][a-z0-9._-]{1,79}$")
    elif expected_slug and entry_id != expected_slug:
        errors.append(f"id '{entry_id}' must match filename stem '{expected_slug}'")

    for req_str in ("model_name", "base_model", "quant", "license", "hardware", "runtime", "contributor", "reproduce_cmd"):
        v = entry.get(req_str)
        if not isinstance(v, str) or not v.strip():
            errors.append(f"{req_str} must be a non-empty string")

    url = entry.get("model_url")
    if not isinstance(url, str) or not (url.startswith("https://") or url.startswith("http://")):
        errors.append("model_url must start with https:// or http://")

    art_type = entry.get("artifact_type")
    if art_type not in VALID_ARTIFACT_TYPES:
        errors.append(f"artifact_type must be one of {VALID_ARTIFACT_TYPES}")

    size_class = entry.get("size_class")
    if size_class not in VALID_SIZE_CLASSES:
        errors.append(f"size_class must be one of {VALID_SIZE_CLASSES}")

    verif = entry.get("verification")
    if verif not in VALID_VERIFICATIONS:
        errors.append(f"verification must be one of {VALID_VERIFICATIONS}")

    dt = entry.get("date")
    if not isinstance(dt, str) or not DATE_RE.match(dt):
        errors.append("date must be YYYY-MM-DD")

    for pfield in ("params_total_b", "params_active_b"):
        pv = entry.get(pfield)
        if pv is not None:
            if not isinstance(pv, (int, float)) or isinstance(pv, bool) or pv <= 0:
                errors.append(f"{pfield} must be a positive number or null")

    if art_type in VALID_ARTIFACT_TYPES and size_class in VALID_SIZE_CLASSES:
        expected_bucket = infer_size_class(entry.get("params_total_b"), art_type)
        if size_class != expected_bucket:
            errors.append(
                f"size_class '{size_class}' does not match expected bucket '{expected_bucket}' "
                f"for params_total_b={entry.get('params_total_b')} and artifact_type='{art_type}'"
            )

    scores = entry.get("scores")
    if not isinstance(scores, dict):
        errors.append("scores must be a JSON object")
        return errors

    _check_pct(errors, "dax_bench_100_pass_at_1", scores.get("dax_bench_100_pass_at_1"), 100.0)
    _check_pct(errors, "dax_bench_100_self_repair", scores.get("dax_bench_100_self_repair"), 100.0)
    _check_pct(errors, "l1_certified", scores.get("l1_certified"), 100.0)
    _check_pct(errors, "l2_certified", scores.get("l2_certified"), 60.0)
    _check_pct(errors, "syntax_rate", scores.get("syntax_rate"), 100.0)
    _check_pct(errors, "schema_ok_rate", scores.get("schema_ok_rate"), 100.0)
    _check_pct(errors, "zero_iferror_rate", scores.get("zero_iferror_rate"), 100.0)
    _check_pct(errors, "false_fix_rate", scores.get("false_fix_rate"), 100.0)
    _check_pct(errors, "false_answer_rate", scores.get("false_answer_rate"), 100.0)

    for v_key in ("dax_bench_hard_v1", "dax_bench_hard_v2"):
        hard_p = scores.get(f"{v_key}_passed")
        hard_t = scores.get(f"{v_key}_total")
        if hard_p is not None or hard_t is not None:
            if not isinstance(hard_p, int) or isinstance(hard_p, bool) or hard_p < 0:
                errors.append(f"scores.{v_key}_passed must be a non-negative integer")
            if not isinstance(hard_t, int) or isinstance(hard_t, bool) or hard_t <= 0:
                errors.append(f"scores.{v_key}_total must be a positive integer")
            if isinstance(hard_p, int) and isinstance(hard_t, int) and hard_p > hard_t:
                errors.append(f"scores.{v_key}_passed cannot exceed {v_key}_total")

    primary_scores = [
        scores.get("dax_bench_100_pass_at_1"),
        scores.get("dax_bench_100_self_repair"),
        scores.get("l1_certified"),
        scores.get("dax_bench_hard_v1_passed"),
        scores.get("dax_bench_hard_v2_passed"),
    ]
    if all(v is None for v in primary_scores):
        errors.append(
            "scores must include at least one headline score "
            "(dax_bench_100_pass_at_1, dax_bench_100_self_repair, l1_certified, dax_bench_hard_v1_passed, or dax_bench_hard_v2_passed)"
        )

    for nonneg in ("median_latency_ms", "tok_per_sec", "ram_gib"):
        nv = scores.get(nonneg)
        if nv is not None and (not isinstance(nv, (int, float)) or isinstance(nv, bool) or nv < 0):
            errors.append(f"scores.{nonneg} must be a non-negative number or null")

    for bflag in ("parser_verified", "engine_verified"):
        bv = scores.get(bflag)
        if bv is not None and not isinstance(bv, bool):
            errors.append(f"scores.{bflag} must be a boolean")

    return errors


def load_entries(entries_dir: Path = DEFAULT_ENTRIES_DIR) -> tuple[list[dict[str, Any]], list[str]]:
    """Load and validate every JSON file in entries_dir."""
    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    seen_ids: set[str] = set()

    if not entries_dir.exists():
        return [], [f"entries directory does not exist: {entries_dir}"]

    files = sorted(entries_dir.glob("*.json"))
    if not files:
        return [], [f"no leaderboard JSON entries found in {entries_dir}"]

    for path in files:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            errors.append(f"{path.name}: invalid JSON ({exc})")
            continue
        item_errors = validate_entry(data, expected_slug=path.stem)
        if item_errors:
            errors.extend(f"{path.name}: {msg}" for msg in item_errors)
            continue
        eid = data["id"]
        if eid in seen_ids:
            errors.append(f"{path.name}: duplicate id '{eid}'")
            continue
        seen_ids.add(eid)
        entries.append(data)

    return entries, errors


def _sort_key(entry: dict[str, Any]) -> tuple[float, float, float, str]:
    s = entry["scores"]
    v2_p = s.get("dax_bench_hard_v2_passed")
    v2_t = s.get("dax_bench_hard_v2_total")
    v2_pct = (v2_p / v2_t * 100.0) if (v2_p is not None and v2_t) else None
    v1_p = s.get("dax_bench_hard_v1_passed")
    v1_t = s.get("dax_bench_hard_v1_total")
    v1_pct = (v1_p / v1_t * 100.0) if (v1_p is not None and v1_t) else None
    bench = s.get("dax_bench_100_pass_at_1")
    repair = s.get("dax_bench_100_self_repair")
    l1 = s.get("l1_certified")
    headline = float(
        v2_pct
        if v2_pct is not None
        else (
            v1_pct
            if v1_pct is not None
            else (bench if bench is not None else (repair if repair is not None else (l1 or 0.0)))
        )
    )
    secondary = float(v1_pct if v1_pct is not None else (repair if repair is not None else (l1 or 0.0)))
    params = float(entry.get("params_total_b") or 9999.0)
    return (-headline, -secondary, params, entry["id"])


def _fmt_hard(scores: dict[str, Any], key_prefix: str = "dax_bench_hard_v1") -> str:
    p = scores.get(f"{key_prefix}_passed")
    t = scores.get(f"{key_prefix}_total")
    if p is None or not t:
        return "-"
    lo, hi = wilson_ci_95(int(p), int(t))
    badge = "Engine" if scores.get("engine_verified") else "Syntax"
    return f"{p}/{t} ({lo:.0f}-{hi:.0f}% CI, {badge})"


def _fmt_score(val: Any, denom: int = 100) -> str:
    if val is None:
        return "-"
    num = float(val)
    if num.is_integer():
        return f"{int(num)}/{denom}"
    return f"{num:.1f}/{denom}"


def _fmt_params(entry: dict[str, Any]) -> str:
    tot = entry.get("params_total_b")
    act = entry.get("params_active_b")
    if tot is None:
        return "API"
    tot_s = f"{int(tot)}B" if float(tot).is_integer() else f"{tot:.1f}B"
    if act is not None and abs(float(act) - float(tot)) > 1e-6:
        act_s = f"{int(act)}B" if float(act).is_integer() else f"{act:.1f}B"
        return f"{tot_s} ({act_s} active)"
    return tot_s


def _fmt_speed(scores: dict[str, Any]) -> str:
    parts: list[str] = []
    if scores.get("tok_per_sec") is not None:
        parts.append(f"{scores['tok_per_sec']:.2f} tok/s")
    if scores.get("ram_gib") is not None:
        parts.append(f"{scores['ram_gib']:.2f} GiB")
    if not parts and scores.get("median_latency_ms") is not None:
        parts.append(f"{scores['median_latency_ms']:.0f} ms median")
    return ", ".join(parts) if parts else "-"


def render_leaderboard_markdown(entries: list[dict[str, Any]]) -> str:
    """Render a plain-English LEADERBOARD.md sorted by score and grouped by model size."""
    sorted_all = sorted(entries, key=_sort_key)
    lines: list[str] = [
        "# Open DAX Model Leaderboard",
        "",
        "Community directory and benchmark scoreboard for open-weight Power BI and Microsoft Fabric DAX models.",
        "",
        "Want to add your own fine-tune, LoRA, quantization, or open baseline? Follow the 3-step guide in [CONTRIBUTING.md](CONTRIBUTING.md) and submit a JSON entry under `leaderboard/entries/`.",
        "",
        "## All models",
        "",
        "| Model | Size | Quant | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 Pass@1 | Certified L1 / L2 | Speed / RAM | Licence | Contributor |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for e in sorted_all:
        s = e["scores"]
        l1 = _fmt_score(s.get("l1_certified"), 100)
        l2 = _fmt_score(s.get("l2_certified"), 60)
        cert = f"{l1} / {l2}" if (l1 != "-" or l2 != "-") else "-"
        model_link = f"[{e['model_name']}]({e['model_url']})"
        bench100 = _fmt_score(s.get("dax_bench_100_pass_at_1"), 100)
        if s.get("dax_bench_100_self_repair") is not None:
            rep = _fmt_score(s.get("dax_bench_100_self_repair"), 100)
            bench100 = f"{bench100} ({rep} repair)" if bench100 != "-" else f"{rep} (repair)"
        lines.append(
            f"| {model_link} | {_fmt_params(e)} | `{e['quant']}` "
            f"| {_fmt_hard(s, 'dax_bench_hard_v2')} "
            f"| {_fmt_hard(s, 'dax_bench_hard_v1')} "
            f"| {bench100} "
            f"| {cert} | {_fmt_speed(s)} | {e['license']} | {e['contributor']} |"
        )

    lines.extend(["", "## By size class", ""])
    for bucket in VALID_SIZE_CLASSES:
        group = [e for e in sorted_all if e["size_class"] == bucket]
        if not group:
            continue
        lines.append(f"### {SIZE_CLASS_LABELS[bucket]}")
        lines.append("")
        lines.append("| Model | Type | Base | DAX-Bench Hard v2 | DAX-Bench Hard v1 | dax-bench-100 | Certified L1 | Hardware | Runtime |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for e in group:
            s = e["scores"]
            bench = _fmt_score(s.get("dax_bench_100_pass_at_1"), 100)
            if s.get("dax_bench_100_self_repair") is not None:
                rep = _fmt_score(s.get("dax_bench_100_self_repair"), 100)
                bench = f"{bench} ({rep} repair)" if bench != "-" else f"{rep} (repair)"
            lines.append(
                f"| [{e['model_name']}]({e['model_url']}) | `{e['artifact_type']}` | `{e['base_model']}` "
                f"| {_fmt_hard(s, 'dax_bench_hard_v2')} | {_fmt_hard(s, 'dax_bench_hard_v1')} | {bench} | {_fmt_score(s.get('l1_certified'), 100)} | {e['hardware']} | {e['runtime']} |"
            )
        lines.append("")

    lines.extend(
        [
            "## How scores are verified",
            "",
            "- **DAX-Bench Hard v2 (100-measure enterprise TMDL + UDFs + 50K-row perf):** Live Microsoft Fabric execution across multi-measure/UDF blast-radius repo debugging, 50,000-row VertiPaq speed optimization, full `DEFINE FUNCTION` + `EVALUATE` queries, and restraint/abstention (`benchmarks/hard/dax_bench_hard_v2.json`).",
            "- **DAX-Bench Hard v1:** Live Tabular / Microsoft Fabric engine execution across 24 adversarial single-measure tasks (80 query slices, exact BLANK vs 0) via `python3 -m dax_eval.hard_runner --mode live --out hard.json`. Reported with 95% Wilson confidence intervals and `Engine` vs `Syntax` badges (see [benchmarks/hard/SPEC.md](benchmarks/hard/SPEC.md)).",
            "- **dax-bench-100:** Generated directly from `python3 -m dax_eval.runner --mode live --out run.json` on the 100-item clean-room suite (`benchmarks/dax_bench_100.json`), then packaged with `python3 -m dax_eval.leaderboard submit`.",
            "- **Certified L1 / L2:** Maintainer-certified live Tabular semantic engine scores documented in [MODEL_CARD.md](MODEL_CARD.md).",
            "- **CI checks:** `./eval.sh` runs `python3 -m dax_eval.leaderboard validate` on every pull request so every JSON entry and this table stay valid and in sync.",
            "",
        ]
    )
    return "\n".join(lines)


def build_entry_from_run(
    run_payload: dict[str, Any],
    *,
    entry_id: str,
    model_name: str,
    model_url: str,
    base_model: str,
    artifact_type: str,
    params_total_b: float | None,
    params_active_b: float | None,
    quant: str,
    license_name: str,
    hardware: str,
    runtime: str,
    contributor: str,
    reproduce_cmd: str,
    tok_per_sec: float | None = None,
    ram_gib: float | None = None,
    sha256: str | None = None,
    notes: str = "",
) -> dict[str, Any]:
    """Convert a live dax_eval.runner or dax_eval.hard_runner JSON payload into a validated leaderboard entry dict."""
    mode = run_payload.get("mode")
    size_class = infer_size_class(params_total_b, artifact_type)

    if mode in ("hard_live", "hard_grade") or (isinstance(mode, str) and mode.startswith("alphadax_")):
        suite_name = str(run_payload.get("suite") or "dax_bench_hard_v1")
        is_v2 = "v2" in suite_name.lower()
        total = int(run_payload.get("items_total", 0))
        min_items = 16 if is_v2 else 18
        if total < min_items:
            raise ValueError(
                f"DAX-Bench Hard leaderboard submissions require at least {min_items} graded items (got items_total={total})."
            )
        passed = int(run_payload.get("passed", 0))
        ff = run_payload.get("false_fix_rate")
        fa = run_payload.get("false_answer_rate")
        scores = {
            "dax_bench_100_pass_at_1": None,
            "dax_bench_100_self_repair": None,
            "dax_bench_hard_v1_passed": None if is_v2 else passed,
            "dax_bench_hard_v1_total": None if is_v2 else total,
            "dax_bench_hard_v2_passed": passed if is_v2 else None,
            "dax_bench_hard_v2_total": total if is_v2 else None,
            "l1_certified": None,
            "l2_certified": None,
            "syntax_rate": round(float(run_payload.get("gate1_rate", 0.0)) * 100.0, 2),
            "schema_ok_rate": None,
            "zero_iferror_rate": round(float(run_payload.get("gate3_rate", 0.0)) * 100.0, 2),
            "false_fix_rate": round(float(ff) * 100.0, 2) if ff is not None else None,
            "false_answer_rate": round(float(fa) * 100.0, 2) if fa is not None else None,
            "median_latency_ms": round(
                float(run_payload.get("median_model_ms") or run_payload.get("median_engine_ms") or 0.0), 1
            ),
            "tok_per_sec": tok_per_sec if tok_per_sec is not None else run_payload.get("live_tok_per_sec"),
            "ram_gib": ram_gib,
            "parser_verified": bool(run_payload.get("syntax_checker_cmd")),
            "engine_verified": bool(run_payload.get("engine_verified", False)),
            "by_family": run_payload.get("by_family", {}),
        }
    elif mode == "live":
        if int(run_payload.get("items_total", 0)) < 100:
            raise ValueError(
                f"Leaderboard submissions require the full 100-item suite (got items_total={run_payload.get('items_total')})."
            )
        pass_pct = round(float(run_payload.get("live_pass_rate", 0.0)) * 100.0, 2)
        self_repair = int(run_payload.get("self_repair", 0))
        scores = {
            "dax_bench_100_pass_at_1": pass_pct if self_repair == 0 else None,
            "dax_bench_100_self_repair": pass_pct if self_repair > 0 else None,
            "l1_certified": None,
            "l2_certified": None,
            "syntax_rate": round(float(run_payload.get("live_syntax_rate", 0.0)) * 100.0, 2),
            "schema_ok_rate": round(float(run_payload.get("live_schema_ok_rate", 0.0)) * 100.0, 2),
            "zero_iferror_rate": round(float(run_payload.get("live_zero_iferror_rate", 0.0)) * 100.0, 2),
            "median_latency_ms": round(float(run_payload.get("live_median_latency_ms", 0.0)), 1),
            "tok_per_sec": tok_per_sec if tok_per_sec is not None else run_payload.get("live_tok_per_sec"),
            "ram_gib": ram_gib,
            "parser_verified": bool(run_payload.get("syntax_checker_cmd")),
            "by_category": run_payload.get("by_category", {}),
        }
        suite_name = "dax_bench_100_v1"
    else:
        raise ValueError("Input file must be a live dax_eval.runner or dax_eval.hard_runner result JSON.")

    entry: dict[str, Any] = {
        "id": entry_id,
        "model_name": model_name,
        "model_url": model_url,
        "base_model": base_model,
        "artifact_type": artifact_type,
        "params_total_b": params_total_b,
        "params_active_b": params_active_b if params_active_b is not None else params_total_b,
        "size_class": size_class,
        "quant": quant,
        "license": license_name,
        "hardware": hardware,
        "runtime": runtime,
        "date": date.today().isoformat(),
        "contributor": contributor,
        "verification": "community_submitted",
        "benchmark_suite": suite_name,
        "scores": scores,
        "reproduce_cmd": reproduce_cmd,
    }
    if sha256:
        entry["sha256"] = sha256
    if notes:
        entry["notes"] = notes
    return entry


def merge_entry_scores(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    """Merge newly evaluated suite scores into an existing leaderboard entry without clobbering other suites."""
    merged = dict(existing)
    for meta_key in ("model_name", "model_url", "base_model", "quant", "license", "hardware", "runtime", "contributor", "reproduce_cmd", "date", "benchmark_suite"):
        if incoming.get(meta_key):
            merged[meta_key] = incoming[meta_key]
    for opt_key in ("sha256", "notes"):
        if incoming.get(opt_key):
            merged[opt_key] = incoming[opt_key]

    old_scores = dict(existing.get("scores") or {})
    new_scores = dict(incoming.get("scores") or {})
    combined_scores = dict(old_scores)
    for k, v in new_scores.items():
        if v is None:
            combined_scores.setdefault(k, None)
        elif k in ("parser_verified", "engine_verified"):
            combined_scores[k] = bool(old_scores.get(k)) or bool(v)
        else:
            combined_scores[k] = v
    merged["scores"] = combined_scores
    return merged


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Validate, render, or submit entries to the Open DAX Model Leaderboard.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_val = sub.add_parser("validate", help="Validate all leaderboard/entries/*.json files and LEADERBOARD.md sync.")
    p_val.add_argument("--entries-dir", type=Path, default=DEFAULT_ENTRIES_DIR)
    p_val.add_argument("--leaderboard-md", type=Path, default=DEFAULT_LEADERBOARD_MD)
    p_val.add_argument("--skip-md-check", action="store_true", help="Validate JSON entries only.")

    p_ren = sub.add_parser("render", help="Render LEADERBOARD.md from leaderboard/entries/*.json.")
    p_ren.add_argument("--entries-dir", type=Path, default=DEFAULT_ENTRIES_DIR)
    p_ren.add_argument("--out", type=Path, default=DEFAULT_LEADERBOARD_MD)
    p_ren.add_argument("--write", action="store_true", help="Write rendered Markdown to --out.")

    p_sub = sub.add_parser("submit", help="Create a leaderboard entry JSON from a live dax-eval --out run.json.")
    p_sub.add_argument("run_json", type=Path)
    p_sub.add_argument("--id", required=True, dest="entry_id")
    p_sub.add_argument("--model-name", required=True)
    p_sub.add_argument("--model-url", required=True)
    p_sub.add_argument("--base-model", required=True)
    p_sub.add_argument("--artifact-type", choices=VALID_ARTIFACT_TYPES, default="standalone")
    p_sub.add_argument("--params-total-b", type=float, default=None)
    p_sub.add_argument("--params-active-b", type=float, default=None)
    p_sub.add_argument("--quant", required=True)
    p_sub.add_argument("--license", required=True, dest="license_name")
    p_sub.add_argument("--hardware", required=True)
    p_sub.add_argument("--runtime", default="llama.cpp")
    p_sub.add_argument("--contributor", required=True)
    p_sub.add_argument("--reproduce-cmd", required=True)
    p_sub.add_argument("--tok-per-sec", type=float, default=None)
    p_sub.add_argument("--ram-gib", type=float, default=None)
    p_sub.add_argument("--sha256", default=None)
    p_sub.add_argument("--notes", default="")
    p_sub.add_argument("--entries-dir", type=Path, default=DEFAULT_ENTRIES_DIR)
    p_sub.add_argument(
        "--merge",
        action="store_true",
        help="Merge new suite scores into an existing leaderboard/entries/<id>.json instead of overwriting it.",
    )
    p_sub.add_argument("--write-leaderboard", action="store_true", help="Also regenerate LEADERBOARD.md after saving.")

    args = ap.parse_args(argv)

    if args.cmd == "validate":
        entries, errors = load_entries(args.entries_dir)
        if not errors and not args.skip_md_check:
            expected_md = render_leaderboard_markdown(entries)
            if not args.leaderboard_md.exists():
                errors.append(f"{args.leaderboard_md} is missing; run `python3 -m dax_eval.leaderboard render --write`")
            elif args.leaderboard_md.read_text(encoding="utf-8") != expected_md:
                errors.append(
                    f"{args.leaderboard_md} is out of date; run `python3 -m dax_eval.leaderboard render --write`"
                )
        payload = {"ok": len(errors) == 0, "entries": len(entries), "errors": errors}
        print(json.dumps(payload))
        return 0 if payload["ok"] else 1

    if args.cmd == "render":
        entries, errors = load_entries(args.entries_dir)
        if errors:
            print(json.dumps({"ok": False, "errors": errors}))
            return 1
        md = render_leaderboard_markdown(entries)
        if args.write:
            args.out.write_text(md, encoding="utf-8")
            print(json.dumps({"ok": True, "entries": len(entries), "wrote": str(args.out)}))
        else:
            print(md)
        return 0

    run_payload = json.loads(args.run_json.read_text(encoding="utf-8"))
    entry = build_entry_from_run(
        run_payload,
        entry_id=args.entry_id,
        model_name=args.model_name,
        model_url=args.model_url,
        base_model=args.base_model,
        artifact_type=args.artifact_type,
        params_total_b=args.params_total_b,
        params_active_b=args.params_active_b,
        quant=args.quant,
        license_name=args.license_name,
        hardware=args.hardware,
        runtime=args.runtime,
        contributor=args.contributor,
        reproduce_cmd=args.reproduce_cmd,
        tok_per_sec=args.tok_per_sec,
        ram_gib=args.ram_gib,
        sha256=args.sha256,
        notes=args.notes,
    )
    out_path = args.entries_dir / f"{args.entry_id}.json"
    if args.merge and out_path.is_file():
        existing = json.loads(out_path.read_text(encoding="utf-8"))
        entry = merge_entry_scores(existing, entry)
    errors = validate_entry(entry, expected_slug=args.entry_id)
    if errors:
        print(json.dumps({"ok": False, "errors": errors}))
        return 1
    args.entries_dir.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(entry, indent=2) + "\n", encoding="utf-8")
    if args.write_leaderboard:
        all_entries, load_errs = load_entries(args.entries_dir)
        if load_errs:
            print(json.dumps({"ok": False, "errors": load_errs}))
            return 1
        DEFAULT_LEADERBOARD_MD.write_text(render_leaderboard_markdown(all_entries), encoding="utf-8")
    print(json.dumps({"ok": True, "entry": str(out_path)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
