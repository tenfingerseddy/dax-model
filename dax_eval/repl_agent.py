"""Autonomous DAX Studio REPL Agent (AlphaDAX-REPL).

Zero benchmark leakage. Connects any OpenAI-compatible local or cloud LLM to a live
Microsoft Fabric / Power BI Tabular semantic model with a read-only `run_dax` REPL tool:
  1. Model can execute read-only `EVALUATE` diagnostic queries to inspect real data
     distributions, VertiPaq blank/orphan rows, Calculation Group items, and baseline
     measure outputs across edge-case slices it chooses itself.
  2. Model can test its candidate `DEFINE MEASURE ... EVALUATE ...` directly on the live
     Tabular Engine before submitting its final JSON answer.
  3. On submission, the harness automatically verifies safety, compile-trap preflight,
     optional `dax-parser` syntax, and live 1-query 5-slice generic execution; any
     compile error is bounced back to the agent for self-repair.
  4. Multiple independent trajectories (or multiple open-weight model families) can be
     pooled with Minimum Bayes Risk Execution-Equivalence Clustering (MBR-Exec).
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
from typing import Any

from dax_eval.alphadax import (
    DIVERSE_HINTS,
    PERF_ANTIPATTERN_KEYS,
    build_generic_probe_queries,
    detect_probe_anomalies,
    execute_candidate_probes,
    format_probe_preview,
    infer_generic_probe_dims,
    select_mbr_exec_winner,
)
from dax_eval.checker import count_antipatterns, strip_measure_header
from dax_eval.hard_runner import (
    DEFAULT_HARD_SUITE,
    FORBIDDEN_METADATA_RE,
    FORBIDDEN_NONDET_RE,
    HARD_SYSTEM_PROMPT,
    _extract_fabric_error_text,
    _syntax_only_repair_issues,
    build_hard_messages,
    execute_dax,
    extract_hard_candidate_v2,
    grade_hard_item,
    normalize_action_by_shape,
    resolve_schema_path,
    summarize_hard_results,
)
from dax_eval.parser_bridge import ExternalSyntaxFn, make_command_syntax_checker, make_jsonl_syntax_checker
from dax_eval.runner import _chat_completion_with_usage, strip_think_for_history

REPL_SYSTEM_ADDON = (
    "\n\nYou have access to a LIVE Microsoft Fabric / Tabular Engine DAX Studio REPL on this exact semantic model!\n"
    "On each turn, reply with ONE valid JSON object (no markdown fences, no prose outside JSON):\n"
    '1. To run a live read-only diagnostic or test query on the model (at most {max_tool_calls} tool calls):\n'
    '   {"tool": "run_dax", "query": "EVALUATE ..."}\n'
    "   Discipline:\n"
    "   - Use compact EVALUATE ROW(...) or TOPN(5, ...) queries to isolate tricky edge cases (dates, orphan/blank rows, FX direction, calc group precedence, semi-additive last dates).\n"
    "   - On 2026 DAX UDF tasks, test a minimal 1-row `DEFINE FUNCTION ... EVALUATE ROW(\"T\", MyFn(...))` BEFORE writing the full `EVALUATE` query.\n"
    "   - On explicit performance/optimization tasks, preserve rewrite intent (`action: \"optimize\"` or `\"optimize_perf\"`, never drifting to `\"fix\"` or `\"keep_baseline\"`) and verify exact baseline parity before submitting.\n"
    "   - On bug-fix tasks, check the unmodified baseline first; if baseline already satisfies every clause of the spec, submit `action: \"keep_baseline\"`.\n"
    "2. Once you have verified your solution on the live engine, reply with your final submission JSON:\n"
    '   {"action": "...", "dax": ..., "measures": ..., "functions": ..., "why": "..."}\n'
    "You have up to {max_steps} turns total (including final submission)."
)


def build_repl_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    max_steps: int = 6,
    max_tool_calls: int = 5,
    prune_context: bool = True,
    udf_guide: bool = True,
    extra_hint: str = "",
) -> list[dict[str, str]]:
    """Build initial system + user messages for an autonomous DAX Studio REPL trajectory."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
    addon = REPL_SYSTEM_ADDON.replace("{max_steps}", str(max_steps)).replace(
        "{max_tool_calls}", str(min(max_tool_calls, max(1, max_steps - 1)))
    )
    sys_msg = base[0]["content"] + addon
    usr_msg = base[1]["content"] + (f"\n{extra_hint}" if extra_hint else "")
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": usr_msg},
    ]


def build_counterexample_probe_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    prune_context: bool = True,
    udf_guide: bool = True,
) -> list[dict[str, str]]:
    """Ask a challenger to derive ONE falsifiable live-Fabric counterexample query BEFORE seeing candidate DAX."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context, udf_guide=udf_guide)
    sys_msg = (
        "You are an adversarial Microsoft Fabric DAX verifier designing ONE falsifiable test query from a specification. "
        "You have NOT seen any candidate solution yet. Derive a single compact read-only EVALUATE query "
        "(using ROW(...) or TOPN(10, ...)) that exposes the single most dangerous semantic trap in the specification "
        "(for example: semi-additive last eligible date per product, orphan blank rows, inactive relationship date role, "
        "calculation group precedence, or Grand Total non-additivity). "
        "Do NOT include DEFINE; candidate DEFINE MEASURE/FUNCTION blocks are prepended automatically. "
        'Reply with ONE valid JSON object only: {"prediction": "short falsifiable rule", "evaluate": "EVALUATE ..."}.'
    )
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": base[1]["content"] + "\n\nDerive ONE falsifiable counterexample EVALUATE query before seeing any candidate answer."},
    ]


def decide_counterexample_winner(
    lead: dict[str, Any],
    challenger: dict[str, Any],
    *,
    lead_passed_test: bool | None,
    challenger_passed_test: bool | None,
) -> tuple[dict[str, Any], str]:
    """Path D evidence-gated selector: keep Lead unless a falsifiable test proves Lead failed and Challenger passed."""
    if lead_passed_test is False and challenger_passed_test is True:
        return challenger, "counterexample_switch_to_challenger"
    if lead_passed_test is True and challenger_passed_test is False:
        return lead, "counterexample_confirmed_lead"
    if lead_passed_test is False and challenger_passed_test is False:
        return lead, "counterexample_both_failed_keep_lead"
    return lead, "counterexample_inconclusive_keep_lead"


def parse_repl_turn(raw_text: str) -> tuple[str, dict[str, Any]]:
    """Parse one REPL model turn into ('tool_call', {query}) | ('final', {...}) | ('parse_error', {})."""
    text = (raw_text or "").strip()
    # Strip <think>...</think> if present
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    if "</think>" in text:
        text = text.split("</think>", 1)[1].strip()

    # Try extracting balanced JSON objects from the end (prefer final JSON block)
    objs: list[dict[str, Any]] = []
    # Strip code fences if wrapped
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    candidates = fenced + [text]
    for blob in candidates:
        s = blob.strip()
        if not s:
            continue
        # Walk balanced braces
        depth = 0
        start = -1
        in_str = False
        esc = False
        for i, ch in enumerate(s):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                if depth == 0:
                    start = i
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0 and start >= 0:
                    frag = s[start : i + 1]
                    try:
                        parsed = json.loads(frag)
                        if isinstance(parsed, dict):
                            objs.append(parsed)
                    except json.JSONDecodeError:
                        pass
                    start = -1

    for obj in reversed(objs):
        if str(obj.get("tool") or "").strip().lower() == "run_dax" and isinstance(obj.get("query"), str):
            return ("tool_call", {"query": obj["query"].strip()})
        if "action" in obj:
            act, dax, meas, fns, why = extract_hard_candidate_v2(json.dumps(obj))
            if act != "parse_error":
                return ("final", {"action": act, "dax": dax, "measures": meas, "functions": fns, "why": why})

    # Fallback to standard extractor
    act, dax, meas, fns, why = extract_hard_candidate_v2(raw_text)
    if act != "parse_error":
        return ("final", {"action": act, "dax": dax, "measures": meas, "functions": fns, "why": why})
    return ("parse_error", {})


def format_repl_table(rows: list[dict[str, Any]], ms: float, max_rows: int = 20) -> str:
    """Format live Fabric query result rows compactly for the agent's context window."""
    if not rows:
        return f"Query succeeded in {ms:.0f}ms. Returned 0 rows."
    shown = rows[:max_rows]
    cols = list(shown[0].keys())
    lines = [f"Query succeeded in {ms:.0f}ms ({len(rows)} rows; showing {len(shown)}):"]
    lines.append(" | ".join(cols))
    for r in shown:
        vals = ["BLANK" if r.get(c) is None else str(r.get(c)) for c in cols]
        lines.append(" | ".join(vals))
    if len(rows) > max_rows:
        lines.append(f"... ({len(rows) - max_rows} more rows omitted)")
    return "\n".join(lines)


def _enrich_engine_error_hint(err_msg: str) -> str:
    """Translate opaque Fabric Tabular Engine errors into actionable DAX diagnostics."""
    msg = (err_msg or "").strip()
    low = msg.lower()
    if "interface not implemented" in low:
        return (
            f"{msg} [Hint: In Microsoft Fabric DAX, 'Interface not implemented' is almost always caused by "
            "SQL-style missing commas before ASC/DESC inside TOPN() or ORDERBY() - write TOPN(1, tbl, [Val], DESC) "
            "or ORDERBY([Val], DESC), never '[Val] DESC'.]"
        )
    if "cannot find table" in low:
        return (
            f"{msg} [Hint: If this table name is a local VAR table variable, DAX does not allow varName[Column] "
            "qualification; iterate over the VAR table and reference [Column] or the original 'ModelTable'[Column].]"
        )
    if "a single value for column" in low:
        return (
            f"{msg} [Hint: A bare column was referenced outside a row context; wrap it with SELECTEDVALUE/MAX/MIN "
            "for scalar comparisons, or iterate with SUMX/FILTER(VALUES(...), ...) / RELATED(...) inside row context.]"
        )
    return msg


def execute_repl_tool_query(
    query: str,
    *,
    workspace_id: str,
    dataset_id: str,
    access_token: str | None = None,
) -> str:
    """Execute one read-only diagnostic DAX query on live Fabric and return formatted observation."""
    q = (query or "").strip()
    if not q:
        return "Tool error: empty DAX query."
    if FORBIDDEN_METADATA_RE.search(q):
        return "Tool error: metadata/DMV functions (INFO.*, $SYSTEM) are disallowed."
    if FORBIDDEN_NONDET_RE.search(q):
        return "Tool error: non-deterministic functions (NOW, TODAY, RAND) are disallowed."
    if "EVALUATE" not in q.upper():
        return "Tool error: query must contain an EVALUATE statement (e.g. EVALUATE ROW(...) or DEFINE MEASURE ... EVALUATE ...)."
    try:
        rows, ms = execute_dax(workspace_id, dataset_id, q, access_token=access_token)
        return format_repl_table(rows, ms)
    except Exception as exc:  # noqa: BLE001
        return f"Tabular Engine error: {_enrich_engine_error_hint(_extract_fabric_error_text(str(exc)))}"


def build_model_fact_card(
    workspace_id: str,
    dataset_id: str,
    schema_text: str,
    *,
    access_token: str | None = None,
) -> str:
    """Build a compact, 100% blind live Model Fact Card (table row counts & date bounds) for any semantic model."""
    tables = sorted(set(re.findall(r"^\s*[-*]\s*(?:\*\*)?'?([A-Za-z][A-Za-z0-9_ ]*?)'?(?:\*\*)?\s*(?:\(|:)", schema_text, re.MULTILINE)))
    if not tables:
        tables = sorted(set(re.findall(r"'([A-Za-z][A-Za-z0-9_ ]+)'\[", schema_text)))
    tables = [t.strip() for t in tables if t.strip()][:10]
    if not tables:
        return ""
    lines = ["## Live Model Fact Card (auto-probed)"]
    branches = [f'ROW("tbl", "{t}", "rows", COUNTROWS(\'{t}\'))' for t in tables]
    try:
        rows, _ = execute_dax(workspace_id, dataset_id, "EVALUATE UNION(" + ", ".join(branches) + ")", access_token=access_token)
        if rows:
            counts = ", ".join(f"{r.get('[tbl]')}: {r.get('[rows]')}" for r in rows)
            lines.append(f"- Table row counts: {counts}")
    except Exception:  # noqa: BLE001
        pass
    # Probe Date table range if a Date table with [Date] column exists in schema
    if re.search(r"'?Date'?\s*\([^)]*\bDate\b|'Date'\[Date\]", schema_text):
        try:
            drows, _ = execute_dax(
                workspace_id,
                dataset_id,
                'EVALUATE ROW("MinDate", MIN(\'Date\'[Date]), "MaxDate", MAX(\'Date\'[Date]))',
                access_token=access_token,
            )
            if drows:
                lines.append(f"- Date range: {drows[0].get('[MinDate]')} to {drows[0].get('[MaxDate]')}")
        except Exception:  # noqa: BLE001
            pass
    return "\n".join(lines) if len(lines) > 1 else ""


def run_repl_live(
    items: list[dict[str, Any]],
    *,
    schema_text: str,
    base_url: str,
    model: str,
    workspace_id: str,
    dataset_id: str,
    suite_name: str = "dax_bench_hard_v1",
    n_trajectories: int = 3,
    max_steps: int = 6,
    max_tool_calls: int = 5,
    max_repair_turns: int = 2,
    max_tokens: int = 6144,
    temperature: float = 0.6,
    top_p: float = 0.95,
    presence_penalty: float = 0.15,
    seed: int = 42,
    api_key: str | None = None,
    access_token: str | None = None,
    external_syntax_fn: ExternalSyntaxFn | None = None,
    syntax_checker_cmd: str | None = None,
    prune_context: bool = True,
    udf_guide: bool = True,
    fact_card: bool = False,
    save_candidates_path: Path | None = None,
    skip_grading: bool = False,
) -> dict[str, Any]:
    """Run autonomous DAX Studio REPL trajectories + MBR-Exec selection against a live Fabric model."""
    schema_dims = infer_generic_probe_dims(schema_text)
    model_fact_md = (
        build_model_fact_card(workspace_id, dataset_id, schema_text, access_token=access_token)
        if fact_card
        else ""
    )
    records: list[dict[str, Any]] = []
    saved_trajectories: dict[str, Any] = {}

    for item in items:
        has_base = bool(item.get("baseline_dax") or item.get("baseline_measures"))
        is_perf = "optimi" in str(item.get("prompt") or "").lower() or "slow" in str(item.get("prompt") or "").lower()
        baseline_sig = None
        baseline_preview = None
        if has_base:
            bprobes = (
                build_generic_probe_queries(item, "fix", item["baseline_dax"], None, None, schema_dims)
                if item.get("baseline_dax")
                else build_generic_probe_queries(
                    item, "patch_measures", None, dict(item.get("baseline_measures") or {}),
                    dict(item.get("baseline_functions") or {}) or None, schema_dims,
                )
            )
            if bprobes:
                bok, bsig, _, _, _, _ = execute_candidate_probes(
                    bprobes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                )
                if bok:
                    baseline_sig = bsig
                    baseline_preview = format_probe_preview(bsig)

        cands: list[dict[str, Any]] = []
        tot_ms = 0.0
        tot_toks = 0
        tot_tools = 0

        for k in range(max(1, n_trajectories)):
            hint = DIVERSE_HINTS[k % len(DIVERSE_HINTS)]
            msgs = build_repl_messages(
                item,
                schema_text,
                max_steps=max_steps,
                max_tool_calls=max_tool_calls,
                prune_context=prune_context,
                udf_guide=udf_guide,
                extra_hint=hint,
            )
            if model_fact_md:
                msgs[1]["content"] += "\n\n" + model_fact_md
            if baseline_preview:
                msgs[1]["content"] += "\n\nLive generic execution preview of current baseline:\n" + baseline_preview
            best_cand: dict[str, Any] | None = None
            tool_calls_used = 0
            repair_turns_used = 0
            total_turns = max(1, max_steps) + max(0, max_repair_turns)

            for step in range(total_turns):
                must_submit = (tool_calls_used >= max_tool_calls) or (step >= max_steps - 1)
                send_msgs = msgs[:2] + msgs[-8:] if len(msgs) > 10 else list(msgs)
                if must_submit and repair_turns_used == 0:
                    send_msgs = list(send_msgs)
                    send_msgs[-1] = {
                        "role": send_msgs[-1]["role"],
                        "content": send_msgs[-1]["content"] + "\n\nFINAL TURN: Submit your final verified JSON object now (do not call run_dax).",
                    }
                raw, ms, toks = _chat_completion_with_usage(
                    base_url=base_url,
                    model=model,
                    messages=send_msgs,
                    max_tokens=max_tokens,
                    temperature=min(0.8, max(0.25, temperature + 0.05 * ((k % 3) - 1) - 0.04 * step)),
                    top_p=top_p,
                    presence_penalty=presence_penalty,
                    seed=seed + k * 31 + step,
                    api_key=api_key,
                )
                tot_ms += ms
                tot_toks += toks
                kind, payload = parse_repl_turn(raw)

                if kind == "tool_call":
                    if not must_submit:
                        tot_tools += 1
                        tool_calls_used += 1
                        obs = execute_repl_tool_query(
                            payload["query"], workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                        )
                        msgs.append({"role": "assistant", "content": strip_think_for_history(raw)})
                        msgs.append({
                            "role": "user",
                            "content": f"Live DAX Studio result ({max(0, max_tool_calls - tool_calls_used)} tool calls left):\n{obs}\n\nNext: run another targeted diagnostic query or submit your final verified JSON object.",
                        })
                        continue
                    if repair_turns_used < max_repair_turns:
                        repair_turns_used += 1
                        msgs.append({"role": "assistant", "content": strip_think_for_history(raw)})
                        msgs.append({
                            "role": "user",
                            "content": "Tool budget is exhausted. Do NOT call run_dax again; submit your ONE final JSON answer object (action, dax/measures/functions, why) now.",
                        })
                        continue

                act, dax, meas, fns, why = extract_hard_candidate_v2(raw)
                act = normalize_action_by_shape(item, act, dax, meas, fns)
                compiled, sig, eng_ms, has_inf, all_blk, ap_cnt = False, None, 0.0, False, True, 0
                comp_issues: list[str] = []
                anomalies: list[str] = []
                if act in ("keep_baseline", "abstain_missing_schema"):
                    compiled = True
                elif act == "parse_error":
                    comp_issues = ["Return ONE valid JSON object with action, dax/measures/functions, and why."]
                else:
                    comp_issues = _syntax_only_repair_issues(act, dax, meas, external_syntax_fn, functions=fns)
                    if not comp_issues:
                        if dax:
                            ap_cnt = sum(v for ak, v in count_antipatterns(strip_measure_header(dax)).items() if ak in PERF_ANTIPATTERN_KEYS)
                        elif meas:
                            for mv in meas.values():
                                ap_cnt += sum(v for ak, v in count_antipatterns(strip_measure_header(mv)).items() if ak in PERF_ANTIPATTERN_KEYS)
                        probes = build_generic_probe_queries(item, act, dax, meas, fns, schema_dims)
                        if probes:
                            compiled, sig, eng_ms, has_inf, all_blk, err_msg = execute_candidate_probes(
                                probes, workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                            )
                            if not compiled and err_msg:
                                comp_issues = [f"Tabular Engine compile error: {_enrich_engine_error_hint(err_msg)}"]
                            elif compiled:
                                anomalies = detect_probe_anomalies(
                                    sig, has_inf_nan=has_inf, all_blank=all_blk, antipatterns=ap_cnt,
                                    is_perf_task=is_perf, has_baseline=has_base, baseline_sig=baseline_sig,
                                )
                        else:
                            compiled = True

                cand = {
                    "action": act, "dax": dax, "measures": meas, "functions": fns, "why": why,
                    "compiled": compiled, "sig": sig, "engine_ms": eng_ms, "antipatterns": ap_cnt,
                    "has_inf_nan": has_inf, "all_blank": all_blk, "raw": raw,
                }
                if compiled or best_cand is None or not best_cand.get("compiled"):
                    best_cand = cand
                severe = [a for a in anomalies if ("Infinity" in a or "EVERY generic slice" in a or "Performance anti-pattern" in a)]
                if (comp_issues or severe) and repair_turns_used < max_repair_turns:
                    repair_turns_used += 1
                    keep_note = f"Keep the EXACT same JSON 'action' value ('{act}') unless keep_baseline/abstain_missing_schema is warranted. " if act != "parse_error" else ""
                    fb = (
                        f"Submission rejected by compiler (repair {repair_turns_used}/{max_repair_turns}). {keep_note}Fix:\n"
                        + "\n".join(f"- {m}" for m in comp_issues)
                        if comp_issues
                        else f"Live probe flagged issues (repair {repair_turns_used}/{max_repair_turns}):\n{format_probe_preview(sig)}\n"
                        + "\n".join(f"- {a}" for a in severe)
                        + f"\n{keep_note}Fix and resubmit."
                    )
                    msgs.append({"role": "assistant", "content": strip_think_for_history(raw)})
                    msgs.append({"role": "user", "content": fb})
                    continue
                break

            cands.append(best_cand or {"action": "parse_error", "dax": None, "measures": None, "functions": None, "why": "empty", "compiled": False, "sig": None})

        winner = select_mbr_exec_winner(cands, baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf)
        saved_trajectories[item["id"]] = {
            "winner": {k: v for k, v in winner.items() if k != "sig"},
            "candidates": [{k: v for k, v in c.items() if k != "sig"} for c in cands],
            "avg_tool_calls": round(tot_tools / max(1, n_trajectories), 2),
            "model_latency_ms": round(tot_ms, 1),
            "completion_tokens": tot_toks,
        }
        if save_candidates_path is not None:
            save_candidates_path.parent.mkdir(parents=True, exist_ok=True)
            save_candidates_path.write_text(json.dumps(saved_trajectories, indent=2) + "\n", encoding="utf-8")

        if skip_grading:
            continue

        res = grade_hard_item(
            item, winner["action"], winner.get("dax"),
            measures=winner.get("measures"), functions=winner.get("functions"),
            workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token,
            external_syntax_fn=external_syntax_fn, run_engine=True,
        )
        res["mbr_reason"] = winner.get("mbr_reason", "")
        res["candidates_compiled"] = sum(1 for c in cands if c.get("compiled"))
        res["avg_tool_calls"] = round(tot_tools / max(1, n_trajectories), 2)
        res["model_latency_ms"] = round(tot_ms, 1)
        res["completion_tokens"] = tot_toks
        records.append(res)

    if skip_grading:
        return {
            "mode": "alphadax_repl_blind_generate",
            "suite": suite_name,
            "model": f"{model} [AlphaDAX-REPL N={n_trajectories} T={max_steps}]",
            "items_total": len(items),
            "saved_candidates": str(save_candidates_path) if save_candidates_path else None,
        }

    return summarize_hard_results(
        records,
        mode="alphadax_repl_live",
        suite_name=suite_name,
        model=f"{model} [AlphaDAX-REPL N={n_trajectories} T={max_steps}]",
        self_repair=max_steps,
        repair_engine_errors=True,
        engine_verified=True,
        syntax_checker_cmd=syntax_checker_cmd,
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="dax-agent: Autonomous DAX Studio REPL + MBR-Exec solver on live Fabric.")
    ap.add_argument("--suite", type=Path, default=DEFAULT_HARD_SUITE)
    ap.add_argument("--schema", type=Path, default=None)
    ap.add_argument("--workspace-id", default=os.environ.get("DAX_HARD_WORKSPACE_ID"))
    ap.add_argument("--dataset-id", default=os.environ.get("DAX_HARD_DATASET_ID"))
    ap.add_argument("--access-token", default=os.environ.get("POWERBI_ACCESS_TOKEN"))
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--model", default="dax-model")
    ap.add_argument("--api-key", default=None)
    ap.add_argument("--n-trajectories", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=6)
    ap.add_argument("--max-tool-calls", type=int, default=5)
    ap.add_argument("--max-repair-turns", type=int, default=2)
    ap.add_argument("--max-tokens", type=int, default=6144)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-prune-context", action="store_true")
    ap.add_argument("--no-udf-guide", action="store_true")
    ap.add_argument("--fact-card", action="store_true")
    ap.add_argument("--save-candidates", type=Path, default=None)
    ap.add_argument("--no-grade", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)

    if not args.workspace_id or not args.dataset_id:
        raise SystemExit("--workspace-id and --dataset-id are required for dax-agent live execution.")

    suite = json.loads(args.suite.read_text(encoding="utf-8"))
    items = list(suite["items"])[: args.limit] if args.limit > 0 else list(suite["items"])
    schema_text = resolve_schema_path(suite, args.suite, args.schema).read_text(encoding="utf-8")

    ext_fn: ExternalSyntaxFn | None = None
    closable = None
    syntax_label = None
    if args.syntax_checker_server:
        closable = make_jsonl_syntax_checker(args.syntax_checker_server)
        ext_fn = closable
        syntax_label = args.syntax_checker_server
    elif args.syntax_checker_cmd:
        ext_fn = make_command_syntax_checker(args.syntax_checker_cmd)
        syntax_label = args.syntax_checker_cmd

    try:
        summary = run_repl_live(
            items,
            schema_text=schema_text,
            base_url=args.base_url,
            model=args.model,
            workspace_id=args.workspace_id,
            dataset_id=args.dataset_id,
            suite_name=str(suite.get("suite") or args.suite.stem),
            n_trajectories=args.n_trajectories,
            max_steps=args.max_steps,
            max_tool_calls=args.max_tool_calls,
            max_repair_turns=args.max_repair_turns,
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            seed=args.seed,
            api_key=args.api_key,
            access_token=args.access_token,
            external_syntax_fn=ext_fn,
            syntax_checker_cmd=syntax_label,
            prune_context=not args.no_prune_context,
            udf_guide=not args.no_udf_guide,
            fact_card=args.fact_card,
            save_candidates_path=args.save_candidates,
            skip_grading=args.no_grade,
        )
        if args.out:
            args.out.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps({k: v for k, v in summary.items() if k != "records"}))
        return 0
    finally:
        if closable is not None:
            closable.close()


if __name__ == "__main__":
    raise SystemExit(main())
