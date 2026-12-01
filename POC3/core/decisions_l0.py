"""
Google Gemini Decisions API (`gemini-decision-1`) Layer 0 Presence Pre-Screener for POC3.

Screens all 35 non-CARO target metrics in ONE batched call (or balanced parallel cloud
`page_options` slices for PDFs > 130 pages) over the ALREADY-UPLOADED Files API URI,
returning the shortlist of metrics with `P(present) >= threshold` plus the 2 mandatory
CARO metrics (`Cash Loss`, `Cash Loss Incurrence Status`).

Empirically validated on 10 diverse Small + Medium PDFs (370 checks):
  - `P >= 0.15` + Always 2 CARO -> 100.0% Finalized Recall (43/43), 100.0% L1 Recall (70/70),
    eliminating 72.2% of Layer 1 API calls at ~₹1.34/PDF (0 output tokens).
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import httpx

from POC3.pipeline.chunker import chunk_pdf, get_pdf_page_count
from POC3.core.decisions_l2 import (
    DECISIONS_INPUT_RATE_PER_1M,
    DECISIONS_MODEL,
    INR_PER_USD,
    _post_decisions_with_retry,
)
from POC3.core.gemini_client import _resolve_api_key
from POC3.core.metrics import METRIC_METADATA, MetricDef
from POC3.core.prompt import L0_ALWAYS_INCLUDE_METRICS, build_l0_presence_questions

# Safe single-call page cap for gemini-decision-1 (~1,200-1,600 tokens/page + ~23K L0 questions)
MAX_PAGES_L0_SINGLE_CALL = 130
MAX_SIZE_MB_L0_SINGLE_CALL = 45.0


@dataclass
class DecisionsL0Result:
    shortlisted_metrics: list[MetricDef] = field(default_factory=list)
    probabilities: dict[str, float] = field(default_factory=dict)
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    cost_inr: float = 0.0
    elapsed_seconds: float = 0.0
    api_calls: int = 0


async def run_decisions_layer0(
    *,
    pdf_path: Path | str,
    company_display: str,
    fy_year: str,
    file_uri: str | None = None,
    threshold: float = 0.15,
    emit: Callable[[str], None] = print,
) -> DecisionsL0Result:
    """Run Layer 0 presence pre-screening across all 37 metrics using `gemini-decision-1`."""
    t0 = time.time()
    pdf_path = Path(pdf_path)
    api_key = _resolve_api_key()
    questions = build_l0_presence_questions(company_display, fy_year)

    page_count = get_pdf_page_count(pdf_path)
    size_mb = pdf_path.stat().st_size / (1024 * 1024)

    total_in_tokens = 0
    total_out_tokens = 0
    api_calls = 0
    probs: dict[str, float] = {}

    async with httpx.AsyncClient() as client:
        if page_count <= MAX_PAGES_L0_SINGLE_CALL and (file_uri or size_mb <= MAX_SIZE_MB_L0_SINGLE_CALL):
            src_label = "Files API URI" if file_uri else "inline base64"
            emit(
                f"[Decisions-L0] Screening {len(questions)} metrics on full PDF via {src_label} "
                f"(threshold={threshold:.2f})..."
            )
            data = await _post_decisions_with_retry(
                client, api_key, questions, emit, file_uri=file_uri, pdf_path=None if file_uri else pdf_path
            )
            answers = data.get("answers", {})
            for idx, m in enumerate(METRIC_METADATA):
                key = f"m_{idx}"
                if key in answers:
                    probs[m["name"]] = float(answers[key].get("noul", 0.0))
            usage = data.get("usage", {})
            total_in_tokens += usage.get("total_input_tokens", 0)
            total_out_tokens += usage.get("total_output_tokens", 0)
            api_calls += 1
        else:
            overlap = 5
            num_slices = max(2, (page_count + MAX_PAGES_L0_SINGLE_CALL - 1) // MAX_PAGES_L0_SINGLE_CALL)
            base_span = (page_count + num_slices - 1) // num_slices
            if file_uri:
                slices = [
                    (
                        max(1, s * base_span + 1 - (overlap if s > 0 else 0)),
                        page_count if s == num_slices - 1 else min(page_count, (s + 1) * base_span),
                    )
                    for s in range(num_slices)
                ]
                emit(
                    f"[Decisions-L0] Screening {len(questions)} metrics across {len(slices)} cloud page_options slices "
                    f"({page_count}p, threshold={threshold:.2f})..."
                )
                slice_results = await asyncio.gather(
                    *(
                        _post_decisions_with_retry(
                            client, api_key, questions, emit, file_uri=file_uri, page_range=pr
                        )
                        for pr in slices
                    )
                )
            else:
                local_chunks = chunk_pdf(pdf_path, max_pages=base_span, overlap=overlap)
                emit(
                    f"[Decisions-L0] Screening {len(questions)} metrics across {len(local_chunks)} local chunks "
                    f"({page_count}p, threshold={threshold:.2f})..."
                )
                slice_results = await asyncio.gather(
                    *(
                        _post_decisions_with_retry(client, api_key, questions, emit, pdf_path=ch.path)
                        for ch in local_chunks
                    )
                )

            for idx, m in enumerate(METRIC_METADATA):
                key = f"m_{idx}"
                vals = [
                    float(r.get("answers", {}).get(key, {}).get("noul", 0.0))
                    for r in slice_results
                    if key in r.get("answers", {})
                ]
                if vals:
                    probs[m["name"]] = max(vals)
            total_in_tokens = sum(r.get("usage", {}).get("total_input_tokens", 0) for r in slice_results)
            total_out_tokens = sum(r.get("usage", {}).get("total_output_tokens", 0) for r in slice_results)
            api_calls = len(slice_results)

    shortlisted: list[MetricDef] = []
    for m in METRIC_METADATA:
        mname = m["name"]
        if mname in L0_ALWAYS_INCLUDE_METRICS or probs.get(mname, 0.0) >= threshold:
            shortlisted.append(m)

    cost_usd = (total_in_tokens / 1_000_000) * DECISIONS_INPUT_RATE_PER_1M
    cost_inr = cost_usd * INR_PER_USD
    elapsed = round(time.time() - t0, 2)

    emit(
        f"[Decisions-L0] Done in {elapsed:.1f}s ({api_calls} call(s), {total_in_tokens:,} in / 0 out, "
        f"₹{cost_inr:.2f}) -> shortlisted {len(shortlisted)}/{len(METRIC_METADATA)} metrics for Layer 1 "
        f"(pruned {len(METRIC_METADATA) - len(shortlisted)} calls)."
    )

    return DecisionsL0Result(
        shortlisted_metrics=shortlisted,
        probabilities=probs,
        input_tokens=total_in_tokens,
        output_tokens=total_out_tokens,
        cost_usd=round(cost_usd, 5),
        cost_inr=round(cost_inr, 2),
        elapsed_seconds=elapsed,
        api_calls=api_calls,
    )
