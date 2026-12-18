"""Optional external DAX syntax verifier bridge (for example tenfingerseddy/dax-parser).

Any external parser command accepts a DAX expression on stdin and either:
  1. Prints JSON: {"ok": true, "diagnostics": []}
     (each diagnostic may be a string or an object with code/line/span/message), or
  2. Exits 0 for valid syntax and non-zero with error text on stdout/stderr.
"""

from __future__ import annotations

import json
import shlex
import subprocess
from typing import Any, Callable

ExternalSyntaxFn = Callable[[str], tuple[bool, list[str]]]


def _format_diagnostic(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()
    if isinstance(item, dict):
        code = str(item.get("code") or "").strip()
        loc = str(item.get("span") or item.get("line") or "").strip()
        msg = str(item.get("message") or "").strip()
        prefix = f"{code}@{loc}" if (code and loc) else (code or loc)
        if prefix and msg:
            return f"{prefix}: {msg}"
        return msg or prefix or json.dumps(item)
    return str(item)


def make_command_syntax_checker(cmd: str, timeout_s: float = 15.0) -> ExternalSyntaxFn:
    """Wrap an external CLI command (such as a dax-parser wrapper) as a syntax verifier."""
    argv = shlex.split(cmd)
    if not argv:
        raise ValueError("syntax checker command must not be empty")

    def _check(expr: str) -> tuple[bool, list[str]]:
        try:
            proc = subprocess.run(
                argv,
                input=expr,
                text=True,
                capture_output=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return False, [f"external_parser_timeout({timeout_s}s)"]
        except OSError as exc:
            return False, [f"external_parser_exec_error({exc})"]

        out = (proc.stdout or "").strip()
        if out.startswith("{"):
            try:
                payload = json.loads(out)
                ok = bool(payload.get("ok", proc.returncode == 0))
                raw_diags = payload.get("diagnostics") or []
                diags = [_format_diagnostic(d) for d in raw_diags if d]
                if not ok and not diags:
                    diags = [f"external_parser_failed(exit={proc.returncode})"]
                return ok, diags
            except json.JSONDecodeError:
                pass

        if proc.returncode == 0:
            return True, []
        err = (proc.stderr or out or f"external_parser_failed(exit={proc.returncode})").strip()
        return False, [line.strip() for line in err.splitlines() if line.strip()][:5]

    return _check
