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
    resolve_schema_path,
    summarize_hard_results,
)
from dax_eval.parser_bridge import ExternalSyntaxFn, make_command_syntax_checker, make_jsonl_syntax_checker
from dax_eval.runner import _chat_completion_with_usage

REPL_SYSTEM_ADDON = (
    "\n\nYou have access to a LIVE Microsoft Fabric / Tabular Engine DAX Studio REPL on this exact semantic model!\n"
    "On each turn, reply with ONE valid JSON object (no markdown fences, no prose outside JSON):\n"
    '1. To run a live read-only diagnostic or test query on the model:\n'
    '   {"tool": "run_dax", "query": "EVALUATE ..."}\n'
    "   Use this to inspect actual table rows/orphans/edge cases, test the unmodified baseline measure, "
    "or test your candidate `DEFINE MEASURE ... EVALUATE ...` on Grand Total, leaf rows, orphan rows, "
    "and empty filter slices BEFORE submitting!\n"
    "2. Once you have verified your solution on the live engine, reply with your final submission JSON:\n"
    '   {"action": "...", "dax": ..., "measures": ..., "functions": ..., "why": "..."}\n'
    "You have up to {max_steps} turns total. Be disciplined: use 1-3 targeted live queries to verify tricky "
    "semantics (BLANK vs 0, Grand Total vs row sum, orphan blank rows, inactive relationships, calc group precedence, "
    "or confirming whether baseline is already right for keep_baseline), then submit your verified final JSON."
)


def build_repl_messages(
    item: dict[str, Any],
    schema_text: str,
    *,
    max_steps: int = 6,
    prune_context: bool = True,
    extra_hint: str = "",
) -> list[dict[str, str]]:
    """Build initial system + user messages for an autonomous DAX Studio REPL trajectory."""
    base = build_hard_messages(item, schema_text, prune_context=prune_context)
    sys_msg = HARD_SYSTEM_PROMPT + REPL_SYSTEM_ADDON.replace("{max_steps}", str(max_steps))
    usr_msg = base[1]["content"] + (f"\n{extra_hint}" if extra_hint else "")
    return [
        {"role": "system", "content": sys_msg},
        {"role": "user", "content": usr_msg},
    ]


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
        return f"Tabular Engine error: {_extract_fabric_error_text(str(exc))}"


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
) -> dict[str, Any]:
    """Run autonomous DAX Studio REPL trajectories + MBR-Exec selection against a live Fabric model."""
    schema_dims = infer_generic_probe_dims(schema_text)
    records: list[dict[str, Any]] = []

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
                item, schema_text, max_steps=max_steps, prune_context=prune_context, extra_hint=hint
            )
            if baseline_preview:
                msgs[1]["content"] += "\n\nLive generic execution preview of current baseline:\n" + baseline_preview
            best_cand: dict[str, Any] | None = None

            for step in range(max(1, max_steps)):
                is_last = step == max_steps - 1
                send_msgs = msgs[:2] + msgs[-8:] if len(msgs) > 10 else list(msgs)
                if is_last:
                    send_msgs = list(send_msgs)
                    send_msgs[-1] = {
                        "role": send_msgs[-1]["role"],
                        "content": send_msgs[-1]["content"] + "\n\nFINAL TURN: Submit your final verified JSON object now.",
                    }
                raw, ms, toks = _chat_completion_with_usage(
                    base_url=base_url,
                    model=model,
                    messages=send_msgs,
                    max_tokens=max_tokens,
                    temperature=min(0.8, max(0.3, temperature + 0.05 * ((k % 3) - 1) - 0.04 * step)),
                    top_p=top_p,
                    presence_penalty=presence_penalty,
                    seed=seed + k * 31 + step,
                    api_key=api_key,
                )
                tot_ms += ms
                tot_toks += toks
                kind, payload = parse_repl_turn(raw)

                if kind == "tool_call" and not is_last:
                    tot_tools += 1
                    obs = execute_repl_tool_query(
                        payload["query"], workspace_id=workspace_id, dataset_id=dataset_id, access_token=access_token
                    )
                    msgs.append({"role": "assistant", "content": raw})
                    msgs.append({
                        "role": "user",
                        "content": f"Live DAX Studio result ({max_steps - 1 - step} turns left):\n{obs}\n\nNext: run another targeted diagnostic query or submit your final verified JSON object.",
                    })
                    continue

                act, dax, meas, fns, why = extract_hard_candidate_v2(raw)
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
                                comp_issues = [f"Tabular Engine compile error: {err_msg}"]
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
                if (comp_issues or severe) and not is_last:
                    keep_note = f"Keep the EXACT same JSON 'action' value ('{act}') unless keep_baseline/abstain_missing_schema is warranted. " if act != "parse_error" else ""
                    fb = (
                        f"Submission rejected by compiler. {keep_note}Fix:\n" + "\n".join(f"- {m}" for m in comp_issues)
                        if comp_issues
                        else f"Live probe flagged issues:\n{format_probe_preview(sig)}\n" + "\n".join(f"- {a}" for a in severe) + f"\n{keep_note}Fix and resubmit."
                    )
                    msgs.append({"role": "assistant", "content": raw})
                    msgs.append({"role": "user", "content": fb})
                    continue
                break

            cands.append(best_cand or {"action": "parse_error", "dax": None, "measures": None, "functions": None, "why": "empty", "compiled": False, "sig": None})

        winner = select_mbr_exec_winner(cands, baseline_sig=baseline_sig, has_baseline=has_base, is_perf_task=is_perf)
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
    ap.add_argument("--max-tokens", type=int, default=6144)
    ap.add_argument("--temperature", type=float, default=0.6)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--syntax-checker-cmd", default=os.environ.get("DAX_PARSER_CMD"))
    ap.add_argument("--syntax-checker-server", default=os.environ.get("DAX_PARSER_SERVER"))
    ap.add_argument("--no-prune-context", action="store_true")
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
            max_tokens=args.max_tokens,
            temperature=args.temperature,
            seed=args.seed,
            api_key=args.api_key,
            access_token=args.access_token,
            external_syntax_fn=ext_fn,
            syntax_checker_cmd=syntax_label,
            prune_context=not args.no_prune_context,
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
