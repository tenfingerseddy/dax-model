"""Unit tests for the zero-dependency DAX-PLE shard planner, hasher, and GGUF validator."""

from __future__ import annotations

import json
from pathlib import Path
import struct

import pytest

from dax_eval.ple_shard import (
    DAX_PLE_PRIMES_64K,
    DAX_PLE_PRIMES_128K,
    QWEN4_EOS_TOKEN_ID,
    QWEN4_LAYER_MULTIPLIERS,
    QWEN4_PLE_HEAD_DIM,
    compute_head_offsets,
    compute_ple_indices,
    inspect_lora_gguf,
    inspect_ple_gguf,
    main as ple_main,
    plan_ple_table,
    verify_ple_shard_compat,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _pack_gguf_str(s: str) -> bytes:
    b = s.encode("utf-8")
    return struct.pack("<Q", len(b)) + b


def _write_synthetic_gguf(
    path: Path,
    *,
    kvs: list[tuple[str, int, bytes]],
    tensors: list[tuple[str, list[int], int]],
) -> Path:
    parts = [b"GGUF", struct.pack("<IQQ", 3, len(tensors), len(kvs))]
    for key, vtype, payload in kvs:
        parts.append(_pack_gguf_str(key))
        parts.append(struct.pack("<I", vtype))
        parts.append(payload)
    for tname, dims, ttype in tensors:
        parts.append(_pack_gguf_str(tname))
        parts.append(struct.pack("<I", len(dims)))
        parts.append(struct.pack(f"<{len(dims)}Q", *dims))
        parts.append(struct.pack("<IQ", ttype, 0))
    path.write_bytes(b"".join(parts))
    return path


def _u64_array_payload(vals: list[int] | tuple[int, ...]) -> bytes:
    return struct.pack("<IQ", 10, len(vals)) + struct.pack(f"<{len(vals)}Q", *[int(v) for v in vals])


def test_ple_head_offsets_and_presets() -> None:
    p64 = plan_ple_table("64k", "q8_0")
    p128 = plan_ple_table("128k", "q8_0")
    assert p64["n_heads"] == 16
    assert p64["padded_rows"] == 1_049_600
    assert 142.0 <= p64["tensor_mb"] <= 143.5
    assert p64["compression_vs_stock_x"] > 80.0
    assert p128["padded_rows"] == 2_099_200
    assert 285.0 <= p128["tensor_mb"] <= 286.0
    assert p128["compression_vs_stock_x"] > 40.0


def test_ple_hashing_matches_cpp_uint64_and_eos_reset() -> None:
    toks = [100, 200, 300, QWEN4_EOS_TOKEN_ID, 400, 500]
    idx = compute_ple_indices(toks, head_vocab_sizes=DAX_PLE_PRIMES_64K)
    assert len(idx) == len(toks)
    offsets, padded = compute_head_offsets(DAX_PLE_PRIMES_64K)
    for row in idx:
        assert len(row) == 16
        for h, val in enumerate(row):
            assert offsets[h] <= val < offsets[h] + DAX_PLE_PRIMES_64K[h]
            assert val < padded

    # Token right after EOS must hash identical to starting a fresh sequence at token 400
    fresh = compute_ple_indices([400, 500], head_vocab_sizes=DAX_PLE_PRIMES_64K)
    assert idx[4] == fresh[0]
    assert idx[5] == fresh[1]


def test_ple_hashing_uint64_wraparound_exact() -> None:
    # Verify exact 64-bit unsigned arithmetic with large token IDs near 248320
    mask = 0xFFFFFFFFFFFFFFFF
    m0, m1, m2 = QWEN4_LAYER_MULTIPLIERS
    t0, t1, t2 = 248000, 247999, 247998
    mix2 = ((t2 * m0) & mask) ^ ((t1 * m1) & mask)
    mix3 = mix2 ^ ((t0 * m2) & mask)
    offsets, _ = compute_head_offsets(DAX_PLE_PRIMES_128K)
    idx = compute_ple_indices([t0, t1, t2], head_vocab_sizes=DAX_PLE_PRIMES_128K)
    assert idx[2][0] == (mix2 % DAX_PLE_PRIMES_128K[0]) + offsets[0]
    assert idx[2][8] == (mix3 % DAX_PLE_PRIMES_128K[8]) + offsets[8]


def test_inspect_and_verify_synthetic_ple_gguf(tmp_path: Path) -> None:
    offsets, padded = compute_head_offsets(DAX_PLE_PRIMES_128K)
    shard2 = _write_synthetic_gguf(
        tmp_path / "dax_ple_128k.gguf",
        kvs=[
            ("general.architecture", 8, _pack_gguf_str("qwen4exp")),
            ("split.no", 2, struct.pack("<H", 1)),
            ("split.count", 2, struct.pack("<H", 2)),
            ("split.tensors.count", 5, struct.pack("<i", 3)),
            ("qwen4exp.ple.layer_multipliers", 9, _u64_array_payload(QWEN4_LAYER_MULTIPLIERS)),
            ("qwen4exp.ple.head_offsets", 9, _u64_array_payload(offsets)),
            ("qwen4exp.ple.head_vocab_sizes", 9, _u64_array_payload(DAX_PLE_PRIMES_128K)),
        ],
        tensors=[("per_layer_token_embd.weight", [QWEN4_PLE_HEAD_DIM, padded], 8)],
    )
    rep = inspect_ple_gguf(shard2)
    assert rep["ok"] is True
    assert rep["n_heads"] == 16
    assert rep["n_rows"] == padded
    assert rep["tensor"]["type_name"] == "Q8_0"

    # Matching synthetic Shard-1 (2 backbone tensors + 1 PLE tensor = 3 total)
    shard1 = _write_synthetic_gguf(
        tmp_path / "qwen4_shard1.gguf",
        kvs=[
            ("general.architecture", 8, _pack_gguf_str("qwen4exp")),
            ("split.no", 2, struct.pack("<H", 0)),
            ("split.count", 2, struct.pack("<H", 2)),
            ("split.tensors.count", 5, struct.pack("<i", 3)),
            ("qwen4exp.ple.layer_multipliers", 9, _u64_array_payload(QWEN4_LAYER_MULTIPLIERS)),
            ("qwen4exp.ple.head_vocab_sizes", 9, _u64_array_payload([10_000_000] * 16)),
        ],
        tensors=[
            ("token_embd.weight", [2048, 248320], 14),
            ("output.weight", [2048, 248320], 14),
        ],
    )
    compat = verify_ple_shard_compat(shard1, shard2)
    assert compat["ok"] is True
    assert compat["n_heads"] == 16


def test_inspect_rejects_overlapping_and_out_of_bounds_heads(tmp_path: Path) -> None:
    bad_offsets = [0, 100]  # Head 0 [0, 500) overlaps Head 1 [100, 600) and exceeds 512 rows
    bad_vocabs = [500, 500]
    bad = _write_synthetic_gguf(
        tmp_path / "bad_ple.gguf",
        kvs=[
            ("general.architecture", 8, _pack_gguf_str("qwen4exp")),
            ("split.no", 2, struct.pack("<H", 1)),
            ("split.count", 2, struct.pack("<H", 2)),
            ("qwen4exp.ple.head_offsets", 9, _u64_array_payload(bad_offsets)),
            ("qwen4exp.ple.head_vocab_sizes", 9, _u64_array_payload(bad_vocabs)),
        ],
        tensors=[("per_layer_token_embd.weight", [QWEN4_PLE_HEAD_DIM, 512], 8)],
    )
    rep = inspect_ple_gguf(bad)
    assert rep["ok"] is False
    assert any("overlapping_heads" in e for e in rep["errors"])
    assert any("exceeds_tensor_rows" in e for e in rep["errors"])


def test_ple_cli_and_patch_file_integrity(capsys: pytest.CaptureFixture[str]) -> None:
    rc = ple_main(["plan", "--preset", "128k", "--quant", "q8_0"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["padded_rows"] == 2_099_200

    patch_path = REPO_ROOT / "patches" / "qwen4_dax_ple_b13501.patch"
    assert patch_path.is_file()
    txt = patch_path.read_text(encoding="utf-8")
    assert "ple_head_offsets_override" in txt
    assert "ple_head_vocab_sizes_override" in txt
    assert "per_layer_token_embd.weight" in txt


def test_inspect_lora_gguf_valid_fused_and_shard1_compat(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    lora = _write_synthetic_gguf(
        tmp_path / "qwen4_fused_lora.gguf",
        kvs=[
            ("general.architecture", 8, _pack_gguf_str("qwen4exp")),
            ("general.type", 8, _pack_gguf_str("adapter")),
            ("adapter.type", 8, _pack_gguf_str("lora")),
            ("adapter.lora.alpha", 6, struct.pack("<f", 32.0)),
        ],
        tensors=[
            ("blk.20.attn_qkv_gate.weight.lora_a", [2048, 32], 1),
            ("blk.20.attn_qkv_gate.weight.lora_b", [32, 12288], 1),
            ("blk.20.ssm_out.weight.lora_a", [4096, 16], 1),
            ("blk.20.ssm_out.weight.lora_b", [16, 2048], 1),
            ("blk.23.attn_q.weight.lora_a", [2048, 16], 1),
            ("blk.23.attn_q.weight.lora_b", [16, 8192], 1),
        ],
    )
    rep = inspect_lora_gguf(lora)
    assert rep["ok"] is True
    assert rep["n_pairs"] == 3
    assert rep["ranks"] == [16, 32]
    assert rep["layer_range"] == [20, 23]
    assert rep["fused_qwen4_layers"] == 1
    assert rep["unfused_qwen4_layers"] == []

    shard1_ok = _write_synthetic_gguf(
        tmp_path / "shard1_ok.gguf",
        kvs=[("general.architecture", 8, _pack_gguf_str("qwen4exp"))],
        tensors=[
            ("blk.20.attn_qkv_gate.weight", [2048, 12288], 14),
            ("blk.20.ssm_out.weight", [4096, 2048], 14),
            ("blk.23.attn_q.weight", [2048, 8192], 14),
        ],
    )
    rc = ple_main(["inspect-lora", str(lora), "--shard1", str(shard1_ok)])
    assert rc == 0
    cli_rep = json.loads(capsys.readouterr().out)
    assert cli_rep["ok"] is True
    assert cli_rep["shard1_checked"] is True

    shard1_bad = _write_synthetic_gguf(
        tmp_path / "shard1_bad.gguf",
        kvs=[("general.architecture", 8, _pack_gguf_str("qwen4exp"))],
        tensors=[
            ("blk.20.attn_qkv_gate.weight", [2048, 8192], 14),  # wrong out dim; missing ssm_out & attn_q
        ],
    )
    bad_compat = inspect_lora_gguf(lora, shard1_path=shard1_bad)
    assert bad_compat["ok"] is False
    assert any("shape_mismatch_vs_shard1" in e for e in bad_compat["errors"])
    assert any("missing_base_tensor_in_shard1" in e for e in bad_compat["errors"])


def test_inspect_lora_gguf_rejects_unfused_qwen4_and_orphan_tensors(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad_lora = _write_synthetic_gguf(
        tmp_path / "unfused_bad.gguf",
        kvs=[
            ("general.architecture", 8, _pack_gguf_str("qwen4exp")),
            ("general.type", 8, _pack_gguf_str("adapter")),
            ("adapter.type", 8, _pack_gguf_str("lora")),
            # Missing adapter.lora.alpha
        ],
        tensors=[
            ("blk.20.attn_qkv.weight.lora_a", [2048, 16], 1),
            ("blk.20.attn_qkv.weight.lora_b", [16, 8192], 1),
            ("blk.20.attn_gate.weight.lora_a", [2048, 16], 1),
            ("blk.20.attn_gate.weight.lora_b", [16, 4096], 1),
            ("blk.23.attn_v.weight.lora_a", [2048, 16], 1),  # orphan lora_a without lora_b
            ("blk.23.attn_k.weight.lora_a", [2048, 16], 1),
            ("blk.23.attn_k.weight.lora_b", [8, 512], 1),  # rank mismatch 16 != 8
        ],
    )
    rc = ple_main(["inspect-lora", str(bad_lora)])
    assert rc == 1
    rep = json.loads(capsys.readouterr().out)
    assert rep["ok"] is False
    assert rep["unfused_qwen4_layers"] == [20]
    assert any("unfused_qwen4_linear_attn_layers" in e for e in rep["errors"])
    assert any("missing_lora_b:blk.23.attn_v.weight" in e for e in rep["errors"])
    assert any("lora_rank_mismatch:blk.23.attn_k.weight" in e for e in rep["errors"])
    assert any("invalid_lora_alpha" in e for e in rep["errors"])
