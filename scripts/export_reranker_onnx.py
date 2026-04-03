#!/usr/bin/env python3
"""
Export multilingual cross-encoder to ONNX INT8 for fast Vietnamese reranking.

Models supported:
  - nreimers/mmarco-mMiniLMv2-L6-H384-v1   (default, ~22M params, faster)
  - cross-encoder/mmarco-mMiniLMv2-L12-H384-v1  (more accurate, ~33M params)

Both are trained on mMARCO — multilingual MS MARCO covering 13 languages
including Vietnamese. They understand Vietnamese legal text well.

Usage:
    # Default (L6, recommended for speed)
    python scripts/export_reranker_onnx.py

    # L12 for higher accuracy
    python scripts/export_reranker_onnx.py --model cross-encoder/mmarco-mMiniLMv2-L12-H384-v1

    # Custom output directory
    python scripts/export_reranker_onnx.py --output ./my_model

Requirements:
    uv pip install optimum[onnxruntime] onnx sentence-transformers
"""

import argparse
import shutil
import sys
import time
from pathlib import Path


def parse_args():
    parser = argparse.ArgumentParser(
        description="Export cross-encoder to ONNX INT8 for Vietnamese reranking",
    )
    parser.add_argument(
        "--model",
        default="nreimers/mmarco-mMiniLMv2-L6-H384-v1",
        help="HuggingFace model ID (default: nreimers/mmarco-mMiniLMv2-L6-H384-v1)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="Output directory (default: models/reranker-onnx/int8)",
    )
    parser.add_argument(
        "--benchmark",
        action="store_true",
        help="Run benchmark after export",
    )
    return parser.parse_args()


def export_to_onnx(model_id: str, output_dir: Path):
    """Step 1: Export PyTorch model to ONNX FP32."""
    from optimum.onnxruntime import ORTModelForSequenceClassification
    from transformers import AutoTokenizer

    print(f"\n{'='*60}")
    print(f"  Step 1: Export {model_id} → ONNX FP32")
    print(f"{'='*60}")

    t0 = time.time()
    fp32_dir = output_dir / "_fp32_tmp"
    fp32_dir.mkdir(parents=True, exist_ok=True)

    model = ORTModelForSequenceClassification.from_pretrained(model_id, export=True)
    tokenizer = AutoTokenizer.from_pretrained(model_id)
    model.save_pretrained(fp32_dir)
    tokenizer.save_pretrained(fp32_dir)

    # Free model from RAM before quantization (important for low-memory systems)
    del model
    import gc, torch
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    fp32_size = sum(f.stat().st_size for f in fp32_dir.rglob("*.onnx")) / 1024 / 1024
    print(f"  FP32 model size: {fp32_size:.1f} MB")
    print(f"  Done in {time.time() - t0:.1f}s")

    return fp32_dir, tokenizer


def quantize_int8(fp32_dir: Path, int8_dir: Path):
    """Step 2: Quantize FP32 → INT8 (dynamic quantization)."""
    from optimum.onnxruntime import ORTQuantizer
    from optimum.onnxruntime.configuration import AutoQuantizationConfig

    print(f"\n{'='*60}")
    print(f"  Step 2: Quantize FP32 → INT8")
    print(f"{'='*60}")

    t0 = time.time()
    int8_dir.mkdir(parents=True, exist_ok=True)

    quantizer = ORTQuantizer.from_pretrained(fp32_dir)
    qconfig = AutoQuantizationConfig.avx512_vnni(is_static=False, per_channel=False)
    quantizer.quantize(save_dir=int8_dir, quantization_config=qconfig)

    # Copy essential files from fp32 to int8
    for filename in ["config.json", "tokenizer.json", "tokenizer_config.json",
                     "special_tokens_map.json", "vocab.txt", "sentencepiece.bpe.model"]:
        src = fp32_dir / filename
        if src.exists():
            shutil.copy2(src, int8_dir / filename)

    int8_size = sum(f.stat().st_size for f in int8_dir.rglob("*.onnx")) / 1024 / 1024
    fp32_size = sum(f.stat().st_size for f in fp32_dir.rglob("*.onnx")) / 1024 / 1024
    reduction = (1 - int8_size / fp32_size) * 100 if fp32_size > 0 else 0

    print(f"  FP32: {fp32_size:.1f} MB → INT8: {int8_size:.1f} MB ({reduction:.0f}% smaller)")
    print(f"  Done in {time.time() - t0:.1f}s")


def cleanup_fp32(fp32_dir: Path):
    """Remove temporary FP32 directory."""
    if fp32_dir.exists():
        shutil.rmtree(fp32_dir)
        print(f"\n  Cleaned up temp FP32 dir")


def benchmark(int8_dir: Path, model_id: str):
    """Benchmark ONNX INT8 vs PyTorch cross-encoder."""
    import numpy as np

    print(f"\n{'='*60}")
    print(f"  Step 3: Benchmark")
    print(f"{'='*60}")

    # Vietnamese legal test pairs
    query = "quyền sử dụng đất theo luật đất đai 2024"
    documents = [
        "Điều 28 Luật Đất đai 2024: Quyền chung của người sử dụng đất bao gồm được cấp Giấy chứng nhận quyền sử dụng đất.",
        "Điều 45 Luật Đất đai 2024: Điều kiện thực hiện các quyền chuyển đổi, chuyển nhượng quyền sử dụng đất.",
        "Nghị định 88/2024/NĐ-CP hướng dẫn thi hành một số điều của Luật Đất đai về bồi thường, hỗ trợ, tái định cư.",
        "Điều 15 Luật Nhà ở 2023: Điều kiện được công nhận quyền sở hữu nhà ở đối với tổ chức, cá nhân trong nước.",
        "Thông tư 01/2024/TT-BTNMT quy định chi tiết về đăng ký đất đai, cấp Giấy chứng nhận quyền sử dụng đất.",
        "Luật Kinh doanh bất động sản 2023 quy định về điều kiện kinh doanh bất động sản và dịch vụ môi giới.",
        "Điều 35 Bộ luật Dân sự 2015: Quyền đối với họ, tên và thay đổi họ tên của cá nhân.",
        "Nghị định 10/2023/NĐ-CP về quản lý, sử dụng đất trồng lúa, bảo vệ quỹ đất nông nghiệp.",
        "Điều 166 Luật Đất đai 2024: Quyền và nghĩa vụ của người sử dụng đất trong việc bảo vệ đất.",
        "Thông báo số 234/TB-VPCP về kết luận của Thủ tướng về phát triển thị trường bất động sản.",
    ]
    pairs = [(query, doc) for doc in documents]

    # ── Benchmark ONNX INT8 ──
    from optimum.onnxruntime import ORTModelForSequenceClassification
    from transformers import AutoTokenizer
    import torch

    tokenizer = AutoTokenizer.from_pretrained(int8_dir)
    ort_model = ORTModelForSequenceClassification.from_pretrained(int8_dir)

    # Warmup
    inputs = tokenizer(pairs[0][0], pairs[0][1], return_tensors="pt",
                       truncation=True, max_length=512)
    _ = ort_model(**inputs)

    # Benchmark
    times_onnx = []
    for _ in range(5):
        t0 = time.time()
        for q, d in pairs:
            inputs = tokenizer(q, d, return_tensors="pt",
                               truncation=True, max_length=512)
            with torch.no_grad():
                output = ort_model(**inputs)
        times_onnx.append(time.time() - t0)

    onnx_scores = []
    for q, d in pairs:
        inputs = tokenizer(q, d, return_tensors="pt",
                           truncation=True, max_length=512)
        with torch.no_grad():
            output = ort_model(**inputs)
        onnx_scores.append(output.logits.item())

    # ── Benchmark PyTorch ──
    from sentence_transformers import CrossEncoder
    ce_model = CrossEncoder(model_id)

    # Warmup
    _ = ce_model.predict(pairs[:1])

    times_pytorch = []
    for _ in range(5):
        t0 = time.time()
        _ = ce_model.predict(pairs)
        times_pytorch.append(time.time() - t0)

    pytorch_scores = ce_model.predict(pairs).tolist()

    # ── Results ──
    avg_onnx = np.mean(times_onnx) * 1000
    avg_pytorch = np.mean(times_pytorch) * 1000
    speedup = avg_pytorch / avg_onnx

    print(f"\n  Test: {len(pairs)} Vietnamese legal documents")
    print(f"\n  {'Method':<20} {'Avg Time':>10} {'Per Doc':>10}")
    print(f"  {'-'*42}")
    print(f"  {'ONNX INT8':<20} {avg_onnx:>8.1f}ms {avg_onnx/len(pairs):>8.1f}ms")
    print(f"  {'PyTorch FP32':<20} {avg_pytorch:>8.1f}ms {avg_pytorch/len(pairs):>8.1f}ms")
    print(f"  {'Speedup':<20} {speedup:>8.1f}x")

    print(f"\n  Score comparison (ONNX INT8 vs PyTorch FP32):")
    print(f"  {'Doc':<5} {'ONNX':>8} {'PyTorch':>8} {'Delta':>8}")
    print(f"  {'-'*31}")
    for i, (os_, ps_) in enumerate(zip(onnx_scores, pytorch_scores)):
        print(f"  {i+1:<5} {os_:>8.3f} {ps_:>8.3f} {abs(os_-ps_):>8.4f}")

    max_delta = max(abs(o - p) for o, p in zip(onnx_scores, pytorch_scores))
    print(f"\n  Max score delta: {max_delta:.4f} (< 0.01 = negligible)")

    # Ranking preservation check
    onnx_ranking = sorted(range(len(onnx_scores)), key=lambda i: -onnx_scores[i])
    pytorch_ranking = sorted(range(len(pytorch_scores)), key=lambda i: -pytorch_scores[i])
    ranking_match = onnx_ranking[:5] == pytorch_ranking[:5]
    print(f"  Top-5 ranking preserved: {'YES' if ranking_match else 'NO'}")
    print(f"  ONNX top-5:    {[i+1 for i in onnx_ranking[:5]]}")
    print(f"  PyTorch top-5: {[i+1 for i in pytorch_ranking[:5]]}")


def main():
    args = parse_args()

    project_root = Path(__file__).parent.parent
    output_dir = Path(args.output) if args.output else project_root / "models" / "reranker-onnx"
    int8_dir = output_dir / "int8"

    print(f"\n  Model:  {args.model}")
    print(f"  Output: {int8_dir}")

    # Step 1: Export
    fp32_dir, tokenizer = export_to_onnx(args.model, output_dir)

    # Step 2: Quantize
    quantize_int8(fp32_dir, int8_dir)

    # Cleanup
    cleanup_fp32(fp32_dir)

    # Write metadata
    metadata = int8_dir / "model_info.txt"
    metadata.write_text(
        f"source_model: {args.model}\n"
        f"format: ONNX INT8 (dynamic quantization)\n"
        f"use_case: Vietnamese legal document reranking\n"
    )

    print(f"\n{'='*60}")
    print(f"  Export complete!")
    print(f"  Model saved to: {int8_dir}")
    print(f"{'='*60}")

    # Step 3: Benchmark (optional)
    if args.benchmark:
        benchmark(int8_dir, args.model)

    print(f"\n  Next steps:")
    print(f"  1. Set in .env: RERANK_BACKEND=cross-encoder")
    print(f"  2. Set in .env: RERANK_CROSS_ENCODER_MODEL={int8_dir}")
    print(f"  3. Restart the server")


if __name__ == "__main__":
    main()
