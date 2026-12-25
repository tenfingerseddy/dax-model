"""Zero-dependency DAX-PLE (Per-Layer Embedding) Shard Toolkit for Qwen4-35B-A3B.

Qwen4-35B-A3B stores a 160M-row hashed n-gram lookup table (`per_layer_token_embd.weight`,
11.52 GB at IQ4_NL / 40.96 GB at BF16) as GGUF Shard-2. Replacing Shard-2 with a compact
DAX-specialized Q8_0 lookup table (64K primes = 142.8 MB, 128K primes = 285.5 MB; 40x to 81x
smaller) keeps 100% of Qwen4's 35B reasoning weights untouched while fitting inside a 16 GiB
2-vCore Microsoft Fabric node or laptop.

This module uses only the Python standard library and provides:
  - Bit-for-bit uint64 XOR-multiply + modulo n-gram hashing matching llama.cpp's
    `src/models/qwen4exp.cpp` (`llm_graph_input_qwen4exp_ple`), including EOS reset.
  - Compact prime-table sizing and RAM/footprint planner (`64k`, `128k`, `256k`).
  - Pure-stdlib GGUF v2/v3 header parser and compact PLE Shard-2 validator (`inspect_ple_gguf`).
  - Cross-shard compatibility checker (`verify_ple_shard_compat`) comparing Shard-1 + Shard-2
    before booting `llama-server`.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import struct
import sys
from typing import Any, BinaryIO

# Exact Qwen4-35B-A3B checkpoint constants (verified from Shard-1 GGUF metadata)
QWEN4_LAYER_MULTIPLIERS: tuple[int, ...] = (23703573157769, 20109073645365, 8052911324071)
QWEN4_EOS_TOKEN_ID = 248044
QWEN4_NGRAM_SIZE = 3
QWEN4_HEADS_PER_NGRAM = 8
QWEN4_PLE_HEAD_DIM = 128
QWEN4_STOCK_SHARD2_BYTES = 11_520_258_048  # Stock IQ4_NL Shard-2 (11.52 GB)

# 16 distinct primes near 65,536 -> 1,049,600 rows (~142.75 MB at Q8_0, 80.7x smaller than stock)
DAX_PLE_PRIMES_64K: tuple[int, ...] = (
    65537, 65539, 65543, 65551, 65557, 65563, 65579, 65581,
    65587, 65599, 65609, 65617, 65629, 65633, 65647, 65651,
)

# 16 distinct primes near 131,072 -> 2,099,200 rows (~285.49 MB at Q8_0, 40.35x smaller than stock)
DAX_PLE_PRIMES_128K: tuple[int, ...] = (
    131071, 131101, 131111, 131113, 131129, 131143, 131149, 131171,
    131203, 131213, 131221, 131231, 131249, 131251, 131267, 131293,
)

# 16 distinct primes near 262,144 -> 4,196,352 rows (~570.7 MB at Q8_0, 20.2x smaller than stock)
DAX_PLE_PRIMES_256K: tuple[int, ...] = (
    262147, 262151, 262153, 262187, 262193, 262217, 262231, 262237,
    262253, 262261, 262271, 262303, 262313, 262321, 262331, 262337,
)

PLE_PRESETS: dict[str, tuple[int, ...]] = {
    "64k": DAX_PLE_PRIMES_64K,
    "128k": DAX_PLE_PRIMES_128K,
    "256k": DAX_PLE_PRIMES_256K,
}

# Bytes per 128-dim row by GGML quantization type
BYTES_PER_ROW_128: dict[str, int] = {
    "q8_0": 136,   # 4 blocks x (2B f16 scale + 32B int8) = 136 bytes
    "f16": 256,    # 128 x 2 bytes
    "bf16": 256,   # 128 x 2 bytes
    "q4_0": 72,    # 4 blocks x (2B f16 scale + 16B nibbles) = 72 bytes
}

GGML_TYPE_NAMES: dict[int, str] = {
    0: "F32",
    1: "F16",
    2: "Q4_0",
    3: "Q4_1",
    6: "Q5_0",
    7: "Q5_1",
    8: "Q8_0",
    9: "Q8_1",
    12: "Q4_K",
    13: "Q5_K",
    14: "Q6_K",
    19: "IQ4_NL",
    30: "BF16",
}

_MASK64 = 0xFFFFFFFFFFFFFFFF
_INT32_MAX = 0x7FFFFFFF


def compute_head_offsets(vocab_sizes: list[int] | tuple[int, ...], align: int = 512) -> tuple[list[int], int]:
    """Return (head_offsets, padded_total_rows) with total rows rounded up to `align`."""
    if not vocab_sizes:
        raise ValueError("vocab_sizes must not be empty")
    if align <= 0:
        raise ValueError("align must be positive")
    offsets: list[int] = []
    cur = 0
    for v in vocab_sizes:
        iv = int(v)
        if iv <= 0:
            raise ValueError(f"Head vocab size must be positive, got {v}")
        offsets.append(cur)
        cur += iv
    padded = ((cur + align - 1) // align) * align
    return offsets, padded


def compute_ple_indices(
    token_ids: list[int] | tuple[int, ...],
    *,
    layer_multipliers: list[int] | tuple[int, ...] = QWEN4_LAYER_MULTIPLIERS,
    head_vocab_sizes: list[int] | tuple[int, ...] = DAX_PLE_PRIMES_128K,
    head_offsets: list[int] | tuple[int, ...] | None = None,
    eos_token_id: int = QWEN4_EOS_TOKEN_ID,
    ngram_size: int = QWEN4_NGRAM_SIZE,
    heads_per_ngram: int = QWEN4_HEADS_PER_NGRAM,
) -> list[list[int]]:
    """Bit-for-bit identical PLE n-gram hashing to llama.cpp `src/models/qwen4exp.cpp`.

    Returns a list of length `len(token_ids)`, where each entry has `(ngram_size - 1) * heads_per_ngram`
    row indices into `per_layer_token_embd.weight`.
    """
    n_heads = (ngram_size - 1) * heads_per_ngram
    if len(head_vocab_sizes) != n_heads:
        raise ValueError(f"Expected {n_heads} head_vocab_sizes, got {len(head_vocab_sizes)}")
    if len(layer_multipliers) < ngram_size:
        raise ValueError(f"Expected at least {ngram_size} layer_multipliers, got {len(layer_multipliers)}")
    offsets = list(head_offsets) if head_offsets is not None else compute_head_offsets(head_vocab_sizes)[0]
    if len(offsets) != n_heads:
        raise ValueError(f"Expected {n_heads} head_offsets, got {len(offsets)}")

    m0 = int(layer_multipliers[0]) & _MASK64
    m1 = int(layer_multipliers[1]) & _MASK64
    m2 = (int(layer_multipliers[2]) & _MASK64) if ngram_size >= 3 else 0
    voc = [int(v) for v in head_vocab_sizes]
    off = [int(o) for o in offsets]
    eos = int(eos_token_id)

    rows_out: list[list[int]] = []
    for i, raw_tok in enumerate(token_ids):
        c0 = int(raw_tok)
        t1 = int(token_ids[i - 1]) if i >= 1 else -1
        cut1 = t1 < 0 or t1 == eos
        c1 = eos if cut1 else t1
        u0 = c0 & _MASK64
        u1 = c1 & _MASK64
        mix2 = ((u0 * m0) & _MASK64) ^ ((u1 * m1) & _MASK64)
        row_idx = [int((mix2 % voc[g]) + off[g]) for g in range(heads_per_ngram)]

        if ngram_size >= 3:
            t2 = -1 if cut1 else (int(token_ids[i - 2]) if i >= 2 else -1)
            cut2 = cut1 or t2 < 0 or t2 == eos
            c2 = eos if cut2 else t2
            u2 = c2 & _MASK64
            mix3 = mix2 ^ ((u2 * m2) & _MASK64)
            for g in range(heads_per_ngram):
                h_i = heads_per_ngram + g
                row_idx.append(int((mix3 % voc[h_i]) + off[h_i]))
        rows_out.append(row_idx)
    return rows_out


def plan_ple_table(preset: str = "128k", quant: str = "q8_0") -> dict[str, Any]:
    """Compute exact row count, byte footprint, and compression ratio for a DAX-PLE preset."""
    key = preset.lower()
    if key not in PLE_PRESETS:
        raise ValueError(f"Unknown preset '{preset}'. Choose from: {', '.join(sorted(PLE_PRESETS))}")
    qkey = quant.lower()
    if qkey not in BYTES_PER_ROW_128:
        raise ValueError(f"Unknown quant '{quant}'. Choose from: {', '.join(sorted(BYTES_PER_ROW_128))}")
    primes = list(PLE_PRESETS[key])
    offsets, padded_rows = compute_head_offsets(primes)
    tensor_bytes = padded_rows * BYTES_PER_ROW_128[qkey]
    return {
        "preset": key,
        "quant": qkey,
        "n_heads": len(primes),
        "head_dim": QWEN4_PLE_HEAD_DIM,
        "head_vocab_sizes": primes,
        "head_offsets": offsets,
        "active_rows": sum(primes),
        "padded_rows": padded_rows,
        "tensor_bytes": tensor_bytes,
        "tensor_mb": round(tensor_bytes / 1e6, 2),
        "compression_vs_stock_x": round(QWEN4_STOCK_SHARD2_BYTES / tensor_bytes, 2),
        "note": "Q8_0 is recommended over Q4_0: 16 prime heads cancel hash collisions via Count-Sketch while Q8_0 preserves per-head precision.",
    }


def _read_exact(fh: BinaryIO, n: int) -> bytes:
    buf = fh.read(n)
    if len(buf) != n:
        raise ValueError(f"Unexpected EOF while reading GGUF header (wanted {n} bytes, got {len(buf)})")
    return buf


def _read_gguf_string(fh: BinaryIO) -> str:
    (slen,) = struct.unpack("<Q", _read_exact(fh, 8))
    if slen > 10_000_000:
        raise ValueError(f"Implausible GGUF string length: {slen}")
    return _read_exact(fh, slen).decode("utf-8", errors="replace")


def _read_gguf_value(fh: BinaryIO, vtype: int, *, max_array_items: int = 1024) -> Any:
    if vtype == 0:
        return struct.unpack("<B", _read_exact(fh, 1))[0]
    if vtype == 1:
        return struct.unpack("<b", _read_exact(fh, 1))[0]
    if vtype == 2:
        return struct.unpack("<H", _read_exact(fh, 2))[0]
    if vtype == 3:
        return struct.unpack("<h", _read_exact(fh, 2))[0]
    if vtype == 4:
        return struct.unpack("<I", _read_exact(fh, 4))[0]
    if vtype == 5:
        return struct.unpack("<i", _read_exact(fh, 4))[0]
    if vtype == 6:
        return struct.unpack("<f", _read_exact(fh, 4))[0]
    if vtype == 7:
        return bool(struct.unpack("<B", _read_exact(fh, 1))[0])
    if vtype == 8:
        return _read_gguf_string(fh)
    if vtype == 9:
        elem_type, arr_len = struct.unpack("<IQ", _read_exact(fh, 12))
        fixed_sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
        if arr_len > max_array_items:
            if elem_type in fixed_sizes:
                fh.seek(arr_len * fixed_sizes[elem_type], 1)
                return f"<array[{arr_len}] type={elem_type}>"
            if elem_type == 8:
                for _ in range(arr_len):
                    (slen,) = struct.unpack("<Q", _read_exact(fh, 8))
                    fh.seek(slen, 1)
                return f"<string_array[{arr_len}]>"
            raise ValueError(f"Unsupported large GGUF array element type {elem_type}")
        return [_read_gguf_value(fh, elem_type, max_array_items=max_array_items) for _ in range(arr_len)]
    if vtype == 10:
        return struct.unpack("<Q", _read_exact(fh, 8))[0]
    if vtype == 11:
        return struct.unpack("<q", _read_exact(fh, 8))[0]
    if vtype == 12:
        return struct.unpack("<d", _read_exact(fh, 8))[0]
    raise ValueError(f"Unknown GGUF value type: {vtype}")


def read_gguf_header(path: Path) -> dict[str, Any]:
    """Read GGUF v2/v3 metadata KVs and tensor descriptors using pure Python stdlib."""
    with path.open("rb") as fh:
        magic = _read_exact(fh, 4)
        if magic != b"GGUF":
            raise ValueError(f"{path} is not a GGUF file (magic={magic!r})")
        version, n_tensors, n_kv = struct.unpack("<IQQ", _read_exact(fh, 20))
        if version not in (2, 3):
            raise ValueError(f"Unsupported GGUF version: {version}")
        kv: dict[str, Any] = {}
        kv_types: dict[str, int] = {}
        for _ in range(n_kv):
            key = _read_gguf_string(fh)
            (vtype,) = struct.unpack("<I", _read_exact(fh, 4))
            kv_types[key] = vtype
            kv[key] = _read_gguf_value(fh, vtype)
        tensors: dict[str, dict[str, Any]] = {}
        for _ in range(n_tensors):
            tname = _read_gguf_string(fh)
            (n_dims,) = struct.unpack("<I", _read_exact(fh, 4))
            dims = list(struct.unpack(f"<{n_dims}Q", _read_exact(fh, 8 * n_dims)))
            ttype, offset = struct.unpack("<IQ", _read_exact(fh, 12))
            tensors[tname] = {
                "dims": dims,
                "type_id": ttype,
                "type_name": GGML_TYPE_NAMES.get(ttype, f"TYPE_{ttype}"),
                "offset": offset,
            }
    return {
        "path": str(path),
        "file_bytes": path.stat().st_size,
        "version": version,
        "n_tensors": n_tensors,
        "n_kv": n_kv,
        "kv": kv,
        "kv_types": kv_types,
        "tensors": tensors,
    }


def _validate_head_ranges(offsets: list[int], vocab_sizes: list[int], n_rows: int) -> list[str]:
    errs: list[str] = []
    if not offsets or not vocab_sizes:
        return ["missing_head_offsets_or_vocab_sizes"]
    if len(offsets) != len(vocab_sizes):
        return [f"head_count_mismatch:{len(offsets)}!={len(vocab_sizes)}"]
    n_h = len(offsets)
    for h in range(n_h):
        o = int(offsets[h])
        v = int(vocab_sizes[h])
        if v <= 0:
            errs.append(f"head_{h}_zero_vocab")
        if o < 0 or o > _INT32_MAX or v > _INT32_MAX or (o + v) > _INT32_MAX:
            errs.append(f"head_{h}_int32_overflow")
        if (o + v) > n_rows:
            errs.append(f"head_{h}_exceeds_tensor_rows:{o + v}>{n_rows}")
    for a in range(n_h):
        for b in range(a + 1, n_h):
            if offsets[a] < offsets[b] + vocab_sizes[b] and offsets[b] < offsets[a] + vocab_sizes[a]:
                errs.append(f"overlapping_heads:{a}_{b}")
    return errs


def inspect_ple_gguf(path: Path) -> dict[str, Any]:
    """Validate a compact DAX-PLE Shard-2 GGUF file against llama.cpp's qwen4exp loader rules."""
    hdr = read_gguf_header(path)
    kv = hdr["kv"]
    tensors = hdr["tensors"]
    errors: list[str] = []

    arch = str(kv.get("general.architecture") or "")
    if arch != "qwen4exp":
        errors.append(f"unexpected_arch:{arch or 'missing'}")

    split_no = kv.get("split.no")
    split_count = kv.get("split.count")
    if split_no != 1 or split_count != 2:
        errors.append(f"unexpected_split:{split_no}/{split_count} (expected 1/2)")

    ple_t = tensors.get("per_layer_token_embd.weight")
    if ple_t is None:
        errors.append("missing_tensor:per_layer_token_embd.weight")
        head_dim = 0
        n_rows = 0
    else:
        dims = ple_t["dims"]
        if len(dims) != 2:
            errors.append(f"unexpected_tensor_rank:{len(dims)}")
            head_dim, n_rows = 0, 0
        else:
            head_dim, n_rows = int(dims[0]), int(dims[1])
            if head_dim != QWEN4_PLE_HEAD_DIM:
                errors.append(f"unexpected_head_dim:{head_dim} (expected {QWEN4_PLE_HEAD_DIM})")

    offsets = kv.get("qwen4exp.ple.head_offsets")
    vocabs = kv.get("qwen4exp.ple.head_vocab_sizes")
    mults = kv.get("qwen4exp.ple.layer_multipliers")
    if isinstance(offsets, list) and isinstance(vocabs, list):
        errors.extend(_validate_head_ranges([int(x) for x in offsets], [int(x) for x in vocabs], n_rows))
    else:
        errors.append("missing_compact_ple_head_metadata")

    file_bytes = hdr["file_bytes"]
    return {
        "ok": len(errors) == 0,
        "path": str(path),
        "file_mb": round(file_bytes / 1e6, 2),
        "compression_vs_stock_x": round(QWEN4_STOCK_SHARD2_BYTES / max(1, file_bytes), 2),
        "arch": arch,
        "split": {"no": split_no, "count": split_count, "tensors_count": kv.get("split.tensors.count")},
        "tensor": ple_t,
        "n_heads": len(vocabs) if isinstance(vocabs, list) else 0,
        "head_dim": head_dim,
        "n_rows": n_rows,
        "max_row": max((int(o) + int(v) for o, v in zip(offsets or [], vocabs or [])), default=0),
        "layer_multipliers": mults,
        "errors": errors,
    }


def verify_ple_shard_compat(shard1_path: Path, shard2_path: Path) -> dict[str, Any]:
    """Verify a compact DAX-PLE Shard-2 GGUF is 100% compatible with a Qwen4-35B Shard-1 GGUF."""
    s1 = read_gguf_header(shard1_path)
    s2_rep = inspect_ple_gguf(shard2_path)
    errors = list(s2_rep["errors"])

    kv1 = s1["kv"]
    arch1 = str(kv1.get("general.architecture") or "")
    if arch1 != "qwen4exp":
        errors.append(f"shard1_unexpected_arch:{arch1 or 'missing'}")

    s1_voc = kv1.get("qwen4exp.ple.head_vocab_sizes")
    if isinstance(s1_voc, list) and s2_rep["n_heads"] != len(s1_voc):
        errors.append(f"head_count_mismatch_vs_shard1:{s2_rep['n_heads']}!={len(s1_voc)}")

    s1_mults = kv1.get("qwen4exp.ple.layer_multipliers")
    s2_mults = s2_rep.get("layer_multipliers")
    if isinstance(s1_mults, list) and isinstance(s2_mults, list) and [int(x) for x in s1_mults] != [int(x) for x in s2_mults]:
        errors.append("layer_multipliers_mismatch_vs_shard1")

    declared_total = kv1.get("split.tensors.count")
    actual_total = s1["n_tensors"] + (1 if s2_rep.get("tensor") else 0)
    if isinstance(declared_total, int) and declared_total != actual_total:
        errors.append(f"total_tensor_count_mismatch:{actual_total}!={declared_total}")

    return {
        "ok": len(errors) == 0,
        "shard1_mb": round(s1["file_bytes"] / 1e6, 2),
        "shard2_mb": s2_rep["file_mb"],
        "combined_gb": round((s1["file_bytes"] + Path(shard2_path).stat().st_size) / 1e9, 2),
        "n_heads": s2_rep["n_heads"],
        "n_rows": s2_rep["n_rows"],
        "errors": errors,
    }


_BLK_TENSOR_RE = re.compile(r"^blk\.(\d+)\.(.+)$")


def inspect_lora_gguf(path: Path, *, shard1_path: Path | None = None) -> dict[str, Any]:
    """Validate a GGUF LoRA adapter (including Qwen4 attn_qkv_gate fusion and optional Shard-1 compat).

    Catches silent llama.cpp load failures before deploying to a Fabric notebook or server:
      - Missing general.type='adapter', adapter.type='lora', or positive adapter.lora.alpha
      - Orphan lora_a/lora_b tensors or inner-rank dimension mismatches
      - Unfused Qwen4 linear-attention tensors (attn_qkv / attn_gate instead of attn_qkv_gate)
      - Optional cross-check against base Shard-1 architecture, tensor names, and matmul shapes
    """
    hdr = read_gguf_header(path)
    kv = hdr["kv"]
    tensors = hdr["tensors"]
    errors: list[str] = []

    arch = str(kv.get("general.architecture") or "")
    gtype = str(kv.get("general.type") or "")
    atype = str(kv.get("adapter.type") or "")
    alpha = kv.get("adapter.lora.alpha")

    if gtype != "adapter":
        errors.append(f"unexpected_general_type:{gtype or 'missing'} (expected 'adapter')")
    if atype != "lora":
        errors.append(f"unexpected_adapter_type:{atype or 'missing'} (expected 'lora')")
    if not isinstance(alpha, (int, float)) or float(alpha) <= 0:
        errors.append(f"invalid_lora_alpha:{alpha!r}")

    a_map: dict[str, dict[str, Any]] = {}
    b_map: dict[str, dict[str, Any]] = {}
    other_tensors: list[str] = []
    for tname, tinfo in tensors.items():
        if tname.endswith(".lora_a"):
            a_map[tname[: -len(".lora_a")]] = tinfo
        elif tname.endswith(".lora_b"):
            b_map[tname[: -len(".lora_b")]] = tinfo
        else:
            other_tensors.append(tname)

    if not a_map and not b_map:
        errors.append("no_lora_tensors_found")
    if other_tensors:
        errors.append(f"unexpected_non_lora_tensors:{len(other_tensors)}")

    bases = sorted(set(a_map) | set(b_map))
    ranks_seen: set[int] = set()
    layers_seen: set[int] = set()
    modules_seen: set[str] = set()
    fused_qwen4_layers: set[int] = set()
    unfused_qwen4_layers: set[int] = set()

    for base in bases:
        ta = a_map.get(base)
        tb = b_map.get(base)
        if ta is None:
            errors.append(f"missing_lora_a:{base}")
            continue
        if tb is None:
            errors.append(f"missing_lora_b:{base}")
            continue
        da = ta["dims"]
        db = tb["dims"]
        if len(da) != 2 or len(db) != 2:
            errors.append(f"non_2d_lora_tensor:{base}:a={da},b={db}")
        elif da[1] != db[0]:
            errors.append(f"lora_rank_mismatch:{base}:a_r={da[1]}!=b_r={db[0]}")
        else:
            ranks_seen.add(int(da[1]))

        m = _BLK_TENSOR_RE.match(base)
        if m:
            layer_idx = int(m.group(1))
            mod_name = m.group(2)
            layers_seen.add(layer_idx)
            modules_seen.add(mod_name)
            if arch == "qwen4exp":
                if mod_name == "attn_qkv_gate.weight":
                    fused_qwen4_layers.add(layer_idx)
                elif mod_name in ("attn_qkv.weight", "attn_gate.weight"):
                    unfused_qwen4_layers.add(layer_idx)

    if unfused_qwen4_layers:
        errors.append(
            f"unfused_qwen4_linear_attn_layers:{sorted(unfused_qwen4_layers)} "
            "(fuse attn_qkv + attn_gate into attn_qkv_gate before loading in llama.cpp)"
        )

    shard1_checked = False
    if shard1_path is not None:
        shard1_checked = True
        s1 = read_gguf_header(shard1_path)
        s1_arch = str(s1["kv"].get("general.architecture") or "")
        if arch and s1_arch and arch != s1_arch:
            errors.append(f"arch_mismatch_vs_shard1:{arch}!={s1_arch}")
        s1_tensors = s1["tensors"]
        for base in bases:
            ta = a_map.get(base)
            tb = b_map.get(base)
            if base not in s1_tensors:
                errors.append(f"missing_base_tensor_in_shard1:{base}")
                continue
            b_dims = s1_tensors[base]["dims"]
            if ta and tb and len(ta["dims"]) == 2 and len(tb["dims"]) == 2 and len(b_dims) == 2:
                if ta["dims"][0] != b_dims[0] or tb["dims"][1] != b_dims[1]:
                    errors.append(
                        f"shape_mismatch_vs_shard1:{base}:lora=({ta['dims'][0]},{tb['dims'][1]})!=base=({b_dims[0]},{b_dims[1]})"
                    )

    return {
        "ok": len(errors) == 0,
        "path": str(path),
        "file_mb": round(hdr["file_bytes"] / 1e6, 2),
        "arch": arch,
        "general_type": gtype,
        "adapter_type": atype,
        "alpha": float(alpha) if isinstance(alpha, (int, float)) else alpha,
        "n_tensors": hdr["n_tensors"],
        "n_pairs": len(set(a_map) & set(b_map)),
        "ranks": sorted(ranks_seen),
        "layer_range": [min(layers_seen), max(layers_seen)] if layers_seen else None,
        "n_layers": len(layers_seen),
        "fused_qwen4_layers": len(fused_qwen4_layers),
        "unfused_qwen4_layers": sorted(unfused_qwen4_layers),
        "target_modules": sorted(modules_seen),
        "shard1_checked": shard1_checked,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Zero-dependency DAX-PLE Shard-2 planner, hasher, and GGUF validator.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_plan = sub.add_parser("plan", help="Show row counts, RAM footprint, and compression ratio for a DAX-PLE preset.")
    p_plan.add_argument("--preset", choices=sorted(PLE_PRESETS), default="128k")
    p_plan.add_argument("--quant", choices=sorted(BYTES_PER_ROW_128), default="q8_0")

    p_insp = sub.add_parser("inspect", help="Inspect and validate a compact DAX-PLE Shard-2 GGUF file.")
    p_insp.add_argument("shard2", type=Path)

    p_ver = sub.add_parser("verify", help="Verify compatibility between Qwen4 Shard-1 and compact DAX-PLE Shard-2.")
    p_ver.add_argument("shard1", type=Path)
    p_ver.add_argument("shard2", type=Path)

    p_lora = sub.add_parser("inspect-lora", help="Validate a GGUF LoRA adapter (including Qwen4 attn_qkv_gate fusion and optional Shard-1 compat).")
    p_lora.add_argument("lora", type=Path)
    p_lora.add_argument("--shard1", type=Path, default=None, help="Optional base Shard-1 GGUF to cross-check tensor names and shapes.")

    p_hash = sub.add_parser("hash", help="Compute exact Qwen4 PLE row indices for a comma-separated list of token IDs.")
    p_hash.add_argument("tokens", help="Comma-separated integer token IDs, e.g. '100,200,300'")
    p_hash.add_argument("--preset", choices=sorted(PLE_PRESETS), default="128k")

    args = ap.parse_args(argv)
    if args.cmd == "plan":
        print(json.dumps(plan_ple_table(args.preset, args.quant), indent=2))
        return 0
    if args.cmd == "inspect":
        rep = inspect_ple_gguf(args.shard2)
        print(json.dumps(rep, indent=2))
        return 0 if rep["ok"] else 1
    if args.cmd == "verify":
        rep = verify_ple_shard_compat(args.shard1, args.shard2)
        print(json.dumps(rep, indent=2))
        return 0 if rep["ok"] else 1
    if args.cmd == "inspect-lora":
        rep = inspect_lora_gguf(args.lora, shard1_path=args.shard1)
        print(json.dumps(rep, indent=2))
        return 0 if rep["ok"] else 1
    if args.cmd == "hash":
        toks = [int(x.strip()) for x in args.tokens.split(",") if x.strip()]
        idx = compute_ple_indices(toks, head_vocab_sizes=PLE_PRESETS[args.preset])
        print(json.dumps({"tokens": toks, "preset": args.preset, "indices": idx}, indent=2))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
