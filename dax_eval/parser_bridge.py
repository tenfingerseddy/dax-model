"""Optional external DAX syntax verifier bridge (for example tenfingerseddy/dax-parser).

Two wire modes are supported:
  1. Per-expression command (`make_command_syntax_checker`):
     Pipes raw DAX on stdin and reads JSON `{"ok": true, "diagnostics": []}` (or exit code).
  2. Persistent JSONL server (`make_jsonl_syntax_checker`):
     Keeps one long-lived parser process open (eliminating .NET/JVM startup overhead),
     sending one `{"expr": "..."}` JSON line per expression and reading one
     `{"ok": true, "diagnostics": []}` JSON line back.
"""

from __future__ import annotations

import atexit
import json
import shlex
import subprocess
import threading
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


def _parse_json_response(line: str, fallback_rc: int = 1) -> tuple[bool, list[str]]:
    payload = json.loads(line)
    ok = bool(payload.get("ok", fallback_rc == 0))
    raw_diags = payload.get("diagnostics") or []
    diags = [_format_diagnostic(d) for d in raw_diags if d]
    if not ok and not diags:
        diags = [f"external_parser_failed(exit={fallback_rc})"]
    return ok, diags


def make_command_syntax_checker(cmd: str, timeout_s: float = 15.0) -> ExternalSyntaxFn:
    """Wrap an external one-shot CLI command (such as a dax-parser wrapper) as a syntax verifier."""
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
                return _parse_json_response(out, fallback_rc=proc.returncode)
            except json.JSONDecodeError:
                pass

        if proc.returncode == 0:
            return True, []
        err = (proc.stderr or out or f"external_parser_failed(exit={proc.returncode})").strip()
        return False, [line.strip() for line in err.splitlines() if line.strip()][:5]

    return _check


class JsonlSyntaxChecker:
    """Thread-safe persistent JSONL parser worker for high-throughput syntax verification."""

    def __init__(self, cmd: str) -> None:
        self._argv = shlex.split(cmd)
        if not self._argv:
            raise ValueError("syntax checker server command must not be empty")
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        atexit.register(self.close)

    def _ensure_started(self) -> subprocess.Popen[str]:
        if self._proc is None or self._proc.poll() is not None:
            self._proc = subprocess.Popen(
                self._argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                bufsize=1,
            )
        return self._proc

    def __call__(self, expr: str) -> tuple[bool, list[str]]:
        with self._lock:
            try:
                proc = self._ensure_started()
                assert proc.stdin is not None and proc.stdout is not None
                proc.stdin.write(json.dumps({"expr": expr}) + "\n")
                proc.stdin.flush()
                line = proc.stdout.readline()
            except OSError as exc:
                self.close()
                return False, [f"external_parser_io_error({exc})"]

            if not line:
                err = ""
                if self._proc is not None and self._proc.stderr is not None:
                    err = self._proc.stderr.read().strip()
                self.close()
                return False, [err or "external_parser_eof"]

            try:
                return _parse_json_response(line.strip(), fallback_rc=1)
            except json.JSONDecodeError as exc:
                return False, [f"external_parser_bad_json({exc})"]

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()

    def __enter__(self) -> JsonlSyntaxChecker:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def make_jsonl_syntax_checker(cmd: str) -> JsonlSyntaxChecker:
    """Create a persistent thread-safe JSONL syntax checker process."""
    return JsonlSyntaxChecker(cmd)
