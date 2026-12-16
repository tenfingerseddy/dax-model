#!/usr/bin/env python3
"""Verify SHA-256 checksums and upload both Apache-2.0 GGUF artifacts to Hugging Face.

Usage:
  HF_TOKEN=... uv run --with huggingface_hub python3 scripts/upload_hf.py
"""

from __future__ import annotations

import argparse
import hashlib
from pathlib import Path
import sys

REPO_ROOT = Path(__file__).resolve().parent.parent

ARTIFACTS = [
    (
        "qwen4_35b_dax_l3_v3_rl.gguf",
        Path.home() / ".cache/dax-specialist/stage7_qwen4_35b_l3_v3_rl1/qwen4_35b_dax_l3_v3_rl.gguf",
        "e5aae6e8bb379a1c33812076c36f0a05336700fd18667ed973bcbdd4e39f9c21",
    ),
    (
        "qwen3_4b_dax_rl_champion_Q4_K_M.gguf",
        Path.home() / ".cache/dax-specialist/stage3b_qwen3_4b_rl/qwen3_4b_dax_rl_champion_Q4_K_M.gguf",
        "68367e2e816dbf9069186263aedb0dfdd8147ad0411e5907f3b77db0b6d5b745",
    ),
]


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description="Upload verified DAX GGUF artifacts to Hugging Face.")
    ap.add_argument("--repo-id", default="tenfingerseddy/dax-model")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    for remote_name, local_path, expected_sha in ARTIFACTS:
        if not local_path.is_file():
            print(f"ERROR: missing local artifact: {local_path}", file=sys.stderr)
            return 1
        actual_sha = sha256_file(local_path)
        if actual_sha != expected_sha:
            print(
                f"ERROR: SHA-256 mismatch for {remote_name}: got {actual_sha}, expected {expected_sha}",
                file=sys.stderr,
            )
            return 1
        print(f"OK {remote_name}: {local_path.stat().st_size:,} bytes, SHA-256 {actual_sha[:12]}...")

    if args.dry_run:
        print(f"[dry-run] Would upload MODEL_CARD.md, LICENSE, and 2 GGUFs to {args.repo_id}")
        return 0

    from huggingface_hub import HfApi

    api = HfApi()
    who = api.whoami()
    print(f"Authenticated on Hugging Face as: {who.get('name')}")
    api.create_repo(repo_id=args.repo_id, repo_type="model", exist_ok=True, private=False)

    api.upload_file(
        path_or_fileobj=str(REPO_ROOT / "MODEL_CARD.md"),
        path_in_repo="README.md",
        repo_id=args.repo_id,
        repo_type="model",
        commit_message="Upload MODEL_CARD.md as README.md (Apache-2.0)",
    )
    api.upload_file(
        path_or_fileobj=str(REPO_ROOT / "LICENSE"),
        path_in_repo="LICENSE",
        repo_id=args.repo_id,
        repo_type="model",
        commit_message="Add Apache-2.0 LICENSE",
    )
    for remote_name, local_path, _ in ARTIFACTS:
        print(f"Uploading {remote_name} -> {args.repo_id}...")
        api.upload_file(
            path_or_fileobj=str(local_path),
            path_in_repo=remote_name,
            repo_id=args.repo_id,
            repo_type="model",
            commit_message=f"Upload verified {remote_name}",
        )

    print(f"DONE: https://huggingface.co/{args.repo_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
