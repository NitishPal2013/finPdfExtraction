"""
POC3 Extractor: Two-Stage Exhaustive Candidate Extraction & LLM Finalization Layer.

Lifecycle (single run):
  1. Upload PDF to Gemini Files API and wait for ACTIVE.
  2. Create Context Cache (system instruction + uploaded PDF).
  3. Layer 1 (Candidate Harvesting): For each of the 37 metrics, dispatch concurrent bounded prompt to harvest ALL mentions across the document.
  4. Layer 2 (LLM Finalization & Precision Selection): For each metric with candidates, dispatch concurrent bounded prompt to verify physical page proofs, enforce Consolidated preference, rank by Audited Table > Notes > Narrative, and select the winner.
  5. Tear down cache and uploaded file in `finally`.
  6. Return in-memory ExtractionResultPOC3 and write Excel/JSON to disk.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import re
import sys as _sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

import httpx
from google.genai import errors as gerrors
from google.genai import types
from pydantic import ValidationError

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in _sys.path:
    _sys.path.insert(0, str(_PROJECT_ROOT))

from POC3.core.cleanup import _is_statutory_pbt_verbatim, apply_pure_json_post_cleanup
from POC3.core.gemini_client import make_async_client, make_sync_client
from POC3.core.metrics import METRIC_METADATA, MetricDef
from POC3.core.models import CandidateListResponse, FinalizedMetricPOC3, CandidateMetricPOC3
from POC3.pipeline.paths import DocPaths3, derive_paths
from POC3.core.prompt import (
    build_candidate_extraction_prompt,
    build_finalization_prompt,
    build_system_instruction,
)
from POC3.pipeline.preprocessor import preprocess_if_needed
from POC3.pipeline.live_tracker import tracker

DEFAULT_MODEL = "gemini-3.1-flash-lite"
BASE_DELAY = 2.0
MAX_DELAY = 60.0

RETRYABLE_NETWORK_ERRORS: tuple[type[BaseException], ...] = (
    gerrors.ServerError,
    httpx.RemoteProtocolError,
    httpx.ReadTimeout,
    httpx.WriteTimeout,
    httpx.ConnectTimeout,
    httpx.PoolTimeout,
    httpx.NetworkError,
    asyncio.TimeoutError,
    ConnectionError,
)


class _ResponseValidationError(Exception):
    """Raised when the model returned data we can't parse or trust."""


class NonRetryablePOC3Failure(SystemExit):
    """Raised on errors we won't keep retrying."""


def _is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, _ResponseValidationError):
        return True
    if isinstance(exc, RETRYABLE_NETWORK_ERRORS):
        return True
    if isinstance(exc, gerrors.ClientError):
        status = getattr(exc, "code", None) or getattr(exc, "status_code", None)
        low = str(exc).lower()
        if "spending cap" in low or "exceeded its monthly" in low:
            return False
        return status == 429
    return False


def _backoff_seconds(attempt: int) -> float:
    base = min(MAX_DELAY, BASE_DELAY * (2 ** (attempt - 1)))
    return base * (0.8 + 0.4 * random.random())


def _wait_for_active(sync_client, file_obj, *, timeout: float = 120.0, interval: float = 1.5):
    deadline = time.time() + timeout
    last_state = None
    while time.time() < deadline:
        refreshed = sync_client.files.get(name=file_obj.name)
        state = getattr(refreshed, "state", None)
        state_str = state.name if hasattr(state, "name") else str(state)
        last_state = state_str
        if state_str.endswith("ACTIVE"):
            return refreshed
        if state_str.endswith("FAILED"):
            raise RuntimeError(f"Files API reported state={state_str} for {file_obj.name}")
        time.sleep(interval)
    raise TimeoutError(f"File {file_obj.name} did not reach ACTIVE within {timeout}s (last state: {last_state})")


@dataclass
class ExtractionResultPOC3:
    company_display: str
    fy_year: str
    model: str
    finalized_consolidated_metrics: list[dict] = field(default_factory=list)
    finalized_standalone_metrics: list[dict] = field(default_factory=list)
    harvested_candidates: dict[str, list[dict]] = field(default_factory=dict)
    consolidated_coverage: dict[str, bool] = field(default_factory=dict)
    standalone_coverage: dict[str, bool] = field(default_factory=dict)
    totals: dict[str, Any] = field(default_factory=dict)

    @property
    def finalized_metrics(self) -> list[dict]:
        return self.finalized_consolidated_metrics

    @property
    def coverage(self) -> dict[str, bool]:
        return self.consolidated_coverage

    @property
    def found_count(self) -> int:
        return sum(1 for v in self.consolidated_coverage.values() if v)

    @property
    def missing_count(self) -> int:
        return sum(1 for v in self.consolidated_coverage.values() if not v)


def _parse_candidate_response(response) -> tuple[list[dict], dict]:
    raw = getattr(response, "text", None) if response is not None else None
    if not raw:
        raise _ResponseValidationError("model returned an empty response body")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as je:
        raise _ResponseValidationError(f"response was not valid JSON ({je}); preview: {raw[:300]!r}") from je
    if not isinstance(parsed, dict):
        raise _ResponseValidationError(f"response top-level is not an object: {type(parsed).__name__}")
    rows = parsed.get("candidates", [])
    if not isinstance(rows, list):
        raise _ResponseValidationError(f"`candidates` is not a list: {type(rows).__name__}")

    kept = []
    for row in rows:
        try:
            validated = CandidateMetricPOC3.model_validate(row)
            kept.append(validated.model_dump())
        except ValidationError:
            continue

    meta = getattr(response, "usage_metadata", None)
    usage = {
        "input_tokens": getattr(meta, "prompt_token_count", 0) or 0,
        "output_tokens": getattr(meta, "candidates_token_count", 0) or 0,
        "cached_tokens": getattr(meta, "cached_content_token_count", 0) or 0,
    }
    return kept, usage


def _parse_finalized_response(response) -> tuple[dict, dict]:
    raw = getattr(response, "text", None) if response is not None else None
    if not raw:
        raise _ResponseValidationError("empty finalization response")
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as je:
        raise _ResponseValidationError(f"finalization not JSON: {je}") from je
    try:
        v = FinalizedMetricPOC3.model_validate(parsed)
    except ValidationError as ve:
        raise _ResponseValidationError(f"finalization schema mismatch: {ve}") from ve

    meta = getattr(response, "usage_metadata", None)
    usage = {
        "input_tokens": getattr(meta, "prompt_token_count", 0) or 0,
        "output_tokens": getattr(meta, "candidates_token_count", 0) or 0,
        "cached_tokens": getattr(meta, "cached_content_token_count", 0) or 0,
    }
    return v.model_dump(), usage


async def _call_with_retry(
    *,
    label: str,
    client,
    model: str,
    contents: str,
    config: types.GenerateContentConfig,
    parse_fn: Callable[[Any], Any],
    emit: Callable[[str], None],
) -> tuple[Any, dict, int, str]:
    attempt = 0
    validation_failures = 0
    network_failures = 0
    call_config = config
    while True:
        attempt += 1
        t0 = time.time()
        try:
            response = await asyncio.wait_for(
                client.models.generate_content(
                    model=model, contents=contents, config=call_config,
                ),
                timeout=180.0,
            )
            raw_text = getattr(response, "text", None) or ""
            parsed, usage = parse_fn(response)
            return parsed, usage, attempt, raw_text
        except Exception as e:
            elapsed = time.time() - t0
            err_type = type(e).__name__
            err_msg = (str(e) or repr(e))[:300]
            low = err_msg.lower()
            # Never swallow billing / spend-cap aborts inside per-metric handlers
            if ("402" in low and "prepayment" in low) or "spending cap" in low or "exceeded its monthly" in low:
                raise
            if not _is_retryable(e):
                msg = f"[{label}] non-retryable {err_type}: {err_msg}"
                emit(msg)
                raise NonRetryablePOC3Failure(msg) from e
            if isinstance(e, _ResponseValidationError):
                validation_failures += 1
                if validation_failures >= 3:
                    msg = f"[{label}] exhausted {validation_failures} validation retries ({err_msg}); skipping metric cleanly."
                    emit(msg)
                    raise NonRetryablePOC3Failure(msg) from e
                # Perturb temperature & seed on validation retry to break out of deterministic empty/malformed responses
                call_config = config.model_copy(
                    update={"temperature": round(0.2 * validation_failures, 2), "seed": 42 + validation_failures * 101}
                )
            else:
                network_failures += 1
                if network_failures >= 6:
                    msg = f"[{label}] exhausted {network_failures} network/rate-limit retries ({err_type}: {err_msg})."
                    emit(msg)
                    raise NonRetryablePOC3Failure(msg) from e
            wait = _backoff_seconds(attempt)
            emit(f"[{label}] attempt {attempt} failed in {elapsed:.1f}s ({err_type}: {err_msg[:160]}); retry in {wait:.1f}s")
            await asyncio.sleep(wait)


async def _harvest_one_metric(
    *,
    metric: MetricDef,
    client,
    model: str,
    cache_name: str | None,
    semaphore: asyncio.Semaphore,
    emit: Callable[[str], None],
    fallback_contents: list | None = None,
    system_instruction: str | None = None,
) -> dict:
    label = f"L1[{metric['name'][:20]}]"
    prompt = build_candidate_extraction_prompt(metric)
    
    if cache_name:
        config = types.GenerateContentConfig(
            cached_content=cache_name,
            response_mime_type="application/json",
            response_schema=CandidateListResponse.model_json_schema(),
            temperature=0.0,
            seed=42,
        )
        contents_payload = prompt
    else:
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=CandidateListResponse.model_json_schema(),
            temperature=0.0,
            seed=42,
        )
        contents_payload = (fallback_contents or []) + [prompt]


    async with semaphore:
        t_acq = time.time()
        # emit(f"[{label}] semaphore acquired at {time.strftime('%X')}, starting execution")
        try:
            candidates, usage, attempts, _ = await _call_with_retry(
                label=label, client=client, model=model,
                contents=contents_payload, config=config, parse_fn=_parse_candidate_response,
                emit=emit,
            )
        except NonRetryablePOC3Failure:
            return {"metric": metric["name"], "status": "error", "candidates": [], "usage": {}}

    elapsed = time.time() - t_acq
    # emit(f"[{label}] Harvested {len(candidates)} candidate(s) in {elapsed:.1f}s total (semaphore-owned)")
    return {
        "metric": metric["name"], "status": "ok",
        "candidates": candidates, "usage": usage, "elapsed_s": round(elapsed, 2)
    }


async def _finalize_one_metric(
    *,
    metric: MetricDef,
    candidates: list[dict],
    client,
    model: str,
    cache_name: str | None,
    semaphore: asyncio.Semaphore,
    emit: Callable[[str], None],
    target_scope: str = "Consolidated",
    fallback_contents: list | None = None,
    system_instruction: str | None = None,
) -> dict:
    label = f"L2[{target_scope[:4]}][{metric['name'][:18]}]"
    if not candidates:
        # emit(f"[{label}] No candidates to finalize — skipping L2 API call")
        default_res = FinalizedMetricPOC3(
            metric_target=metric["name"],
            final_value=None,
            winning_candidate=None,
            rejection_audit_log=[f"[LAYER 1]: 0 {target_scope} candidate mentions found across entire document. Bypassed Layer 2 finalization."]
        ).model_dump()
        return {"metric": metric["name"], "status": "ok", "finalized": default_res, "usage": {}, "target_scope": target_scope}

    prompt = build_finalization_prompt(metric, candidates, target_scope=target_scope)
    
    if cache_name:
        config = types.GenerateContentConfig(
            cached_content=cache_name,
            response_mime_type="application/json",
            response_schema=FinalizedMetricPOC3.model_json_schema(),
            temperature=0.0,
            seed=42,
        )
        contents_payload = prompt
    else:
        config = types.GenerateContentConfig(
            system_instruction=system_instruction,
            response_mime_type="application/json",
            response_schema=FinalizedMetricPOC3.model_json_schema(),
            temperature=0.0,
            seed=42,
        )
        contents_payload = (fallback_contents or []) + [prompt]


    async with semaphore:
        t_acq = time.time()
        # emit(f"[{label}] semaphore acquired at {time.strftime('%X')}, starting execution")
        try:
            finalized, usage, attempts, _ = await _call_with_retry(
                label=label, client=client, model=model,
                contents=contents_payload, config=config, parse_fn=_parse_finalized_response,
                emit=emit,
            )
        except NonRetryablePOC3Failure:
            default_res = FinalizedMetricPOC3(
                metric_target=metric["name"],
                final_value=None,
                winning_candidate=None,
                rejection_audit_log=["[LAYER 2 ERROR]: Finalization call failed."]
            ).model_dump()
            return {"metric": metric["name"], "status": "error", "finalized": default_res, "usage": {}, "target_scope": target_scope}

    elapsed = time.time() - t_acq
    val = _apply_pbt_safety_with_repair(
        finalized=finalized,
        candidates=candidates,
        metric_name=metric["name"],
        target_scope=target_scope,
        label=label,
        emit=emit,
    )

    # emit(f"[{label}] Finalized: {'FOUND (' + str(val) + ')' if val is not None else 'REJECTED ALL'} in {elapsed:.1f}s")
    return {
        "metric": metric["name"], "status": "ok",
        "finalized": finalized, "usage": usage, "elapsed_s": round(elapsed, 2),
        "target_scope": target_scope
    }


def _apply_pbt_safety_with_repair(
    finalized: dict,
    candidates: list[dict],
    metric_name: str,
    target_scope: str,
    label: str,
    emit: Callable[[str], None] = print,
) -> Any:
    """Repair L2 winner from a matching non-PBT candidate before wiping on statutory PBT substring."""
    val = finalized.get("final_value")
    win = finalized.get("winning_candidate")
    if val is not None and win is not None:
        verbatim = win.get("verbatim_source_text", "") or ""
        if "Margin" not in metric_name and any(m_type in metric_name for m_type in ["EBIT", "EBITDA"]):
            if _is_statutory_pbt_verbatim(verbatim):
                win_pg = win.get("page_number")
                norm_val = _normalize_val(val)
                repair_cand = None
                for c in candidates:
                    c_verb = c.get("verbatim_source_text", "") or ""
                    if _is_statutory_pbt_verbatim(c_verb):
                        continue
                    c_val = c.get("current_year_value")
                    if win_pg is not None and c.get("page_number") == win_pg and _normalize_val(c_val) is not None:
                        c_scope = str(c.get("entity_context", "")).strip().lower()
                        if c_scope in (target_scope.lower(), "unclear", "") or repair_cand is None:
                            repair_cand = c
                            if c_scope == target_scope.lower():
                                break
                if repair_cand is None and norm_val is not None:
                    for c in candidates:
                        c_verb = c.get("verbatim_source_text", "") or ""
                        if not _is_statutory_pbt_verbatim(c_verb) and _normalize_val(c.get("current_year_value")) == norm_val:
                            repair_cand = c
                            break
                if repair_cand is not None:
                    finalized["winning_candidate"] = dict(repair_cand)
                    finalized["final_value"] = str(repair_cand["current_year_value"])
                    _append_audit_log(
                        finalized,
                        f"[REPAIRED via Non-PBT Candidate Match]: Replaced statutory PBT quote on p.{win_pg} with non-PBT candidate {repair_cand.get('verbatim_source_text', '')[:80]!r}.",
                    )
                    return finalized["final_value"]

                emit(f"[{label}] Deterministic rejection triggered: candidate verbatim '{win.get('verbatim_source_text')}' is statutory PBT, NOT {metric_name}!")
                finalized["final_value"] = None
                finalized["winning_candidate"] = None
                _append_audit_log(
                    finalized,
                    f"[REJECTED via Deterministic Python Rule]: Rejected '{win.get('verbatim_source_text')}' on page {win.get('page_number')} as it represents Profit Before Tax (PBT) rather than {metric_name}.",
                )
                return None
    return val


def _enforce_standalone_only_lock(
    finalized_cons: list[dict],
    finalized_std: list[dict],
    max_cons_prob: float,
    emit: Callable[[str], None] = print,
) -> None:
    """Enforce Standalone-Only Vision Scope Lock after hybrid escalation."""
    for c_item, s_item in zip(finalized_cons, finalized_std):
        if c_item.get("final_value") is not None:
            old_val = c_item["final_value"]
            old_win = c_item.get("winning_candidate")
            if s_item.get("final_value") is None:
                s_item["final_value"] = old_val
                if isinstance(old_win, dict):
                    win_copy = dict(old_win)
                    win_copy["entity_context"] = "Standalone"
                    s_item["winning_candidate"] = win_copy
                else:
                    s_item["winning_candidate"] = old_win
                _append_audit_log(
                    s_item,
                    f"[VISION SCOPE LOCK - Standalone-Only PDF]: Moved '{old_val}' from Consolidated post-escalation (max P(cons)={max_cons_prob:.2f}).",
                )
            c_item["final_value"] = None
            c_item["winning_candidate"] = None
            _append_audit_log(
                c_item,
                f"[CLEARED via Vision Scope Lock]: PDF has no Consolidated Financial Statements (max P(cons)={max_cons_prob:.2f}).",
            )
    emit(f"[Hybrid-L2] Re-applied Vision Standalone-Only Scope Lock post-escalation (max P(cons)={max_cons_prob:.2f}).")


# ── Deterministic Post-Processing Firewalls & Guards ─────────────────────────
_PRE_DEP_RE = re.compile(
    r"\b(ebitda|ebidta|pbdit|pbidt|pbdita|pbdt)\b|"
    r"\bbefore\b[^.;\n]{0,65}\b(depreciation|amorti[sz]ation)\b",
    re.IGNORECASE,
)
_POST_DEP_RE = re.compile(
    r"\b(after|less\s*:?|net\s+of)\s+(depreciation|amorti[sz]ation)\b",
    re.IGNORECASE,
)
_EXPLICIT_EBIT_CUE_RE = re.compile(
    r"\b(ebit\s+margin|pbit\s+margin|operating\s+ebit|ebit\s*/|pbit\s*/)\b",
    re.IGNORECASE,
)


def _normalize_val(v: Any) -> Any:
    """Normalize extracted currency/percentage strings to comparable floats when possible."""
    if v is None:
        return None
    s = str(v).replace("%", "").replace(",", "").replace("₹", "").replace("Rs.", "").replace("Rs", "").strip().lower()
    for word in ["crore", "crores", "cr", "lakh", "lakhs", "lac", "lacs", "million", "millions", "mn", "billion", "billions", "bn", "inr", "usd"]:
        s = s.replace(word, "").strip()
    try:
        return float(s)
    except ValueError:
        return s


def _is_pre_depreciation_text(text: str) -> bool:
    """Return True if text explicitly describes a pre-depreciation (EBITDA/PBDIT) measure."""
    if not text:
        return False
    return bool(_PRE_DEP_RE.search(text)) and not bool(_POST_DEP_RE.search(text))


def _has_explicit_ebit_cue(text: str) -> bool:
    """Return True if text explicitly identifies EBIT/PBIT or post-depreciation operating profit."""
    if not text:
        return False
    return bool(_EXPLICIT_EBIT_CUE_RE.search(text)) or bool(_POST_DEP_RE.search(text))


def _append_audit_log(item: dict, entry: str) -> None:
    if not isinstance(item.get("rejection_audit_log"), list):
        item["rejection_audit_log"] = []
    item["rejection_audit_log"].append(entry)


def _apply_post_processing_guards(metrics: list[dict], scope_name: str, emit: Callable[[str], None] = print) -> None:
    """Apply deterministic cross-metric consistency and anti-hallucination firewalls."""
    m_map = {m["metric_target"]: m for m in metrics}

    # Guard 1: Smarter EBIT Margin vs EBITDA Margin Guard
    ebit_m = m_map.get("EBIT Margin")
    ebitda_m = m_map.get("EBITDA Margin")
    if ebit_m and ebit_m.get("final_value") is not None:
        ebit_m_verbatim = (ebit_m.get("winning_candidate") or {}).get("verbatim_source_text", "") or ""
        if _is_pre_depreciation_text(ebit_m_verbatim):
            emit(f"[{scope_name}] Pre-depreciation verbatim detected in EBIT Margin ({ebit_m.get('final_value')}). Applying Pre-Depreciation Margin Guard.")
            ebit_m["final_value"] = None
            ebit_m["winning_candidate"] = None
            _append_audit_log(
                ebit_m,
                "[REJECTED via Deterministic Pre-Depreciation Margin Guard]: Verbatim text describes a pre-depreciation (EBITDA/PBDIT) margin, not EBIT Margin.",
            )

    if ebit_m and ebitda_m:
        val1 = ebit_m.get("final_value")
        val2 = ebitda_m.get("final_value")
        val1_clean = _normalize_val(val1)
        val2_clean = _normalize_val(val2)
        if val1_clean is not None and val2_clean is not None and val1_clean == val2_clean:
            def _source_text(m_obj: dict) -> str:
                wc = m_obj.get("winning_candidate") or {}
                parts = [
                    wc.get("verbatim_source_text") or "",
                    wc.get("table_or_section") or "",
                    wc.get("table_or_section_title") or "",
                ]
                return " ".join(str(p) for p in parts if p)

            ebit_src = _source_text(ebit_m)
            ebitda_src = _source_text(ebitda_m)

            case_a = (_is_pre_depreciation_text(ebit_src) or _is_pre_depreciation_text(ebitda_src)) and not _has_explicit_ebit_cue(ebit_src)

            emit(f"[{scope_name}] Duplicate Margin detected (EBIT Margin: {val1}, EBITDA Margin: {val2}). Applying EBIT/EBITDA Margin Guard.")
            if case_a:
                ebit_m["final_value"] = None
                ebit_m["winning_candidate"] = None
                _append_audit_log(
                    ebit_m,
                    f"[REJECTED via Deterministic EBIT/EBITDA Margin Guard]: Identical margin value ('{val1}') matches explicit pre-depreciation/EBITDA source text. Kept EBITDA Margin and rejected duplicate EBIT Margin.",
                )
            else:
                ebitda_m["final_value"] = None
                ebitda_m["winning_candidate"] = None
                _append_audit_log(
                    ebitda_m,
                    f"[REJECTED via Deterministic EBIT/EBITDA Margin Guard]: EBITDA Margin cannot equal EBIT Margin (identical value '{val2}'). Rejected duplicate EBITDA Margin in favor of EBIT Margin.",
                )

    # Guard 2: EBITDA vs Adjusted EBITDA Duplicate Firewall
    ebitda = m_map.get("EBITDA")
    adj_ebitda = m_map.get("Adjusted EBITDA")
    if ebitda and adj_ebitda:
        val_eb = ebitda.get("final_value")
        val_adj = adj_ebitda.get("final_value")
        val_eb_clean = _normalize_val(val_eb)
        val_adj_clean = _normalize_val(val_adj)
        if val_eb_clean is not None and val_adj_clean is not None and val_eb_clean == val_adj_clean:
            win_adj = adj_ebitda.get("winning_candidate") or {}
            verbatim = (win_adj.get("verbatim_source_text", "") or "").lower()
            adj_keywords = ["exceptional", "adjustment", "one-time", "pro-forma", "adjusted", "normalized", "extraordinary"]
            if not any(kw in verbatim for kw in adj_keywords):
                emit(f"[{scope_name}] Duplicate EBITDA/Adjusted EBITDA detected (EBITDA: {val_eb}, Adjusted EBITDA: {val_adj}). Applying Adjusted EBITDA Duplicate Firewall.")
                adj_ebitda["final_value"] = None
                adj_ebitda["winning_candidate"] = None
                _append_audit_log(
                    adj_ebitda,
                    f"[REJECTED via Deterministic Adjusted EBITDA Duplicate Firewall]: Adjusted EBITDA equals unadjusted EBITDA ('{val_adj}') but verbatim text contains no adjustment keywords. Rejected duplicate Adjusted EBITDA.",
                )

    # Guard 3: Consolidated CARO Cash Loss Firewall
    if scope_name == "Consolidated":
        for m_target in ["Cash Loss", "Cash Loss Incurrence Status"]:
            m_item = m_map.get(m_target)
            if m_item and m_item.get("final_value") is not None:
                win = m_item.get("winning_candidate") or {}
                verbatim = (win.get("verbatim_source_text", "") or "").lower()
                ref_log = (win.get("forensic_reasoning_log", "") or "").lower()
                if any(kw in verbatim or kw in ref_log for kw in ["caro", "clause", "xvii"]):
                    emit(f"[{scope_name}] Standalone CARO Cash Loss leaked into Consolidated for {m_target}. Applying CARO Firewall.")
                    m_item["final_value"] = None
                    m_item["winning_candidate"] = None
                    _append_audit_log(
                        m_item,
                        "[REJECTED via Deterministic CARO Firewall]: Standalone CARO Clause (xvii) details are not applicable to Consolidated Financial Statements.",
                    )

    # Guard 4: Statutory PBT + EBIT/Adjusted EBIT Pre-Depreciation & EBITDA Duplicate Firewalls
    for target_name in ("EBIT", "EBITDA", "Adjusted EBIT", "Adjusted EBITDA"):
        item = m_map.get(target_name)
        if item and item.get("final_value") is not None:
            verbatim = (item.get("winning_candidate") or {}).get("verbatim_source_text", "") or ""
            if _is_statutory_pbt_verbatim(verbatim):
                emit(f"[{scope_name}] Statutory PBT leaked into {target_name} ({item.get('final_value')}). Applying PBT Firewall.")
                item["final_value"] = None
                item["winning_candidate"] = None
                _append_audit_log(
                    item,
                    f"[REJECTED via Deterministic PBT Firewall]: '{target_name}' cannot be sourced from statutory Profit Before Tax (PBT: '{verbatim[:120]}').",
                )

    for target_name in ("EBIT", "Adjusted EBIT"):
        item = m_map.get(target_name)
        if item and item.get("final_value") is not None:
            verbatim = (item.get("winning_candidate") or {}).get("verbatim_source_text", "") or ""
            if _is_pre_depreciation_text(verbatim):
                emit(f"[{scope_name}] Pre-depreciation verbatim leaked into {target_name} ({item.get('final_value')}). Applying Pre-Depreciation EBIT Firewall.")
                item["final_value"] = None
                item["winning_candidate"] = None
                _append_audit_log(
                    item,
                    f"[REJECTED via Deterministic Pre-Depreciation EBIT Firewall]: '{target_name}' cannot be sourced from a pre-depreciation (EBITDA/PBDIT) line item.",
                )

    adj_ebit = m_map.get("Adjusted EBIT")
    if ebitda and adj_ebit:
        val_eb = ebitda.get("final_value")
        val_adj = adj_ebit.get("final_value")
        val_eb_clean = _normalize_val(val_eb)
        val_adj_clean = _normalize_val(val_adj)
        if val_eb_clean is not None and val_adj_clean is not None and val_eb_clean == val_adj_clean:
            emit(f"[{scope_name}] Duplicate EBITDA/Adjusted EBIT detected (EBITDA: {val_eb}, Adjusted EBIT: {val_adj}). Applying Adjusted EBIT/EBITDA Duplicate Firewall.")
            adj_ebit["final_value"] = None
            adj_ebit["winning_candidate"] = None
            _append_audit_log(
                adj_ebit,
                f"[REJECTED via Deterministic Adjusted EBIT/EBITDA Duplicate Firewall]: Adjusted EBIT (after D&A) cannot equal EBITDA ('{val_adj}', before D&A). Rejected duplicate Adjusted EBIT.",
            )


async def run_extraction(
    doc: DocPaths3,
    *,
    model: str = DEFAULT_MODEL,
    concurrency: int = 4,
    cache_ttl_seconds: int = 7200,
    l2_mode: str = "flash",
    decisions_confidence_threshold: float = 0.85,
    l0_prescreen: bool = False,
    l0_threshold: float = 0.15,
    preuploaded_file: Any | None = None,
    progress_callback: Callable[[str], None] | None = None,
) -> ExtractionResultPOC3:
    if l2_mode not in ("flash", "decisions", "hybrid"):
        raise ValueError(f"Invalid l2_mode={l2_mode!r}; expected 'flash', 'decisions', or 'hybrid'.")
    emit: Callable[[str], None] = progress_callback or print
    async_client = make_async_client()
    sync_client = make_sync_client()

    system_instruction = build_system_instruction(doc.company_display, doc.fy_year)
    uploaded_file = None
    cache = None
    t_total = time.time()

    emit("=" * 70)
    emit(f"POC3 (Two-Stage Candidate Harvesting & Finalization) — {model} | L0: {'decisions' if l0_prescreen else 'off'} | L2: {l2_mode}")
    emit(f"PDF:        {doc.pdf_path}")
    emit(f"Company:    {doc.company_display}   |   FY: {doc.fy_year}")
    emit(f"Metrics:    {len(METRIC_METADATA)}  |  Concurrency: {concurrency}")
    emit("=" * 70)

    try:
        t_up = time.time()
        tracker.update(doc.pdf_path, "PREPROCESSING", "Checking compression thresholds...")
        # Compress PDF if it exceeds size limits
        actual_pdf_paths = preprocess_if_needed(doc.pdf_path, size_threshold_mb=30.0)
        if isinstance(actual_pdf_paths, str):
            actual_pdf_paths = [actual_pdf_paths]
            
        semaphore = asyncio.Semaphore(concurrency)
        harvested_candidates: dict[str, list[dict]] = {m["name"]: [] for m in METRIC_METADATA}
        
        uploaded_files = []
        caches = []
        l0_res = None
        all_l1_results: list[dict] = []
        target_metrics_for_l1 = list(METRIC_METADATA)

        for chunk_idx, path_str in enumerate(actual_pdf_paths):
            actual_pdf_path = Path(path_str)
            chunk_label = f" (Chunk {chunk_idx+1}/{len(actual_pdf_paths)})" if len(actual_pdf_paths) > 1 else ""
            
            if getattr(sync_client._api_client, "vertexai", False):
                emit(f"[prepare] loading {actual_pdf_path.name} in-memory for Vertex AI…")
                pdf_bytes = actual_pdf_path.read_bytes()
                pdf_part = types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf")
                content_to_cache = [pdf_part]
            elif preuploaded_file is not None and chunk_idx == 0 and len(actual_pdf_paths) == 1:
                uploaded_file = preuploaded_file
                uploaded_files.append(uploaded_file)
                emit(f"[upload] using pre-uploaded ACTIVE file — {uploaded_file.name}")
                content_to_cache = [uploaded_file]
            else:
                tracker.update(doc.pdf_path, "UPLOADING", f"Chunk {chunk_idx+1}/{len(actual_pdf_paths)}")
                emit(f"[upload] sending {actual_pdf_path.name} to Gemini Files API…")
                uploaded_file = await asyncio.to_thread(sync_client.files.upload, file=str(actual_pdf_path))
                uploaded_files.append(uploaded_file)
                emit(f"[upload] done in {time.time() - t_up:.1f}s — {uploaded_file.name}")

                t_active = time.time()
                uploaded_file = await asyncio.to_thread(_wait_for_active, sync_client, uploaded_file)
                emit(f"[upload] file ACTIVE in {time.time() - t_active:.1f}s")
                content_to_cache = [uploaded_file]

            # Helper to create context cache asynchronously (run in parallel with L0 when L0 is enabled)
            async def _create_cache_async():
                t_c = time.time()
                emit(f"[cache] creating ttl={cache_ttl_seconds}s{chunk_label} …")
                try:
                    c_obj = await asyncio.to_thread(
                        sync_client.caches.create,
                        model=model,
                        config=types.CreateCachedContentConfig(
                            contents=content_to_cache,
                            system_instruction=system_instruction,
                            ttl=f"{cache_ttl_seconds}s",
                        ),
                    )
                    caches.append(c_obj)
                    emit(f"[cache] ready in {time.time() - t_c:.1f}s — {c_obj.name}")
                    return c_obj.name
                except Exception as e:
                    err_msg = str(e)
                    if "400" in err_msg and "INVALID_ARGUMENT" in err_msg:
                        emit(f"[WARNING] File rejected by Gemini API Context Cache (likely exceeds Token/Size limits). Using fallback direct content mode. Error: {err_msg[:100]}...")
                        return None
                    raise

            # Run Layer 0 Pre-Screening AND Context Cache creation concurrently on chunk 0!
            if l0_prescreen and chunk_idx == 0:
                from POC3.core.decisions_l0 import run_decisions_layer0

                tracker.update(doc.pdf_path, "L0_SCREENING", "Layer 0 Pre-Screen + Context Cache (parallel)")
                emit("\n--- LAYER 0: DECISIONS API PRESENCE PRE-SCREENING (+ PARALLEL CACHE) ---")
                l0_uri = getattr(uploaded_files[0], "uri", None) if len(uploaded_files) == 1 and len(actual_pdf_paths) == 1 else None
                l0_res, cache_name = await asyncio.gather(
                    run_decisions_layer0(
                        pdf_path=doc.pdf_path,
                        company_display=doc.company_display,
                        fy_year=doc.fy_year,
                        file_uri=l0_uri,
                        threshold=l0_threshold,
                        emit=emit,
                    ),
                    _create_cache_async(),
                )
                target_metrics_for_l1 = l0_res.shortlisted_metrics
            else:
                cache_name = await _create_cache_async()

            # Layer 1: Candidate Harvesting for this chunk (only shortlisted metrics if L0 enabled)
            tracker.update(doc.pdf_path, "HARVESTING", f"Layer 1 on Chunk {chunk_idx+1}/{len(actual_pdf_paths)} ({len(target_metrics_for_l1)} metrics)")
            emit(f"\n--- LAYER 1: EXHAUSTIVE CANDIDATE HARVESTING{chunk_label} ({len(target_metrics_for_l1)}/{len(METRIC_METADATA)} metrics) ---")
            l1_tasks = [
                _harvest_one_metric(
                    metric=m, client=async_client, model=model,
                    cache_name=cache_name, semaphore=semaphore, emit=emit,
                    fallback_contents=content_to_cache, system_instruction=system_instruction
                )
                for m in target_metrics_for_l1
            ]
            l1_results = await asyncio.gather(*l1_tasks)
            all_l1_results.extend(l1_results)

            for res in l1_results:
                harvested_candidates[res["metric"]].extend(res.get("candidates", []))
        l1_results = all_l1_results

        # Layer 2: Finalization & Precision Selection (Dual-Scope: Consolidated & Standalone)
        tracker.update(doc.pdf_path, "FINALIZING", f"Layer 2 Finalization ({l2_mode})")
        emit(f"\n--- LAYER 2: FINALIZATION & PRECISION SELECTION (DUAL-SCOPE | MODE: {l2_mode.upper()}) ---")

        l2_results: list[dict] = []
        decisions_res = None
        finalized_cons: list[dict] = []
        finalized_std: list[dict] = []
        cons_coverage: dict[str, bool] = {}
        std_coverage: dict[str, bool] = {}

        use_flash_l2_fallback = False
        if l2_mode in ("decisions", "hybrid"):
            from POC3.core.decisions_l2 import run_decisions_layer2

            # Reuse already-uploaded Gemini Files API URI (avoids duplicate upload & base64 overhead)
            reusable_uri = (
                getattr(uploaded_files[0], "uri", None)
                if len(uploaded_files) == 1 and len(actual_pdf_paths) == 1
                else None
            )
            try:
                decisions_res = await run_decisions_layer2(
                    pdf_path=doc.pdf_path,
                    harvested_candidates=harvested_candidates,
                    fy_year=doc.fy_year,
                    file_uri=reusable_uri,
                    confidence_threshold=decisions_confidence_threshold,
                    emit=emit,
                )
            except Exception as dec_err:
                err_s = str(dec_err)
                if l2_mode == "hybrid" and "HTTP 400" in err_s and "402" not in err_s:
                    emit(f"[Hybrid-L2 WARNING] Decisions API HTTP 400 ({err_s[:160]}); falling back to Flash-Lite L2 cleanly.")
                    decisions_res = None
                    use_flash_l2_fallback = True
                else:
                    raise

            if not use_flash_l2_fallback and decisions_res is not None:
                finalized_cons = decisions_res.finalized_consolidated
                finalized_std = decisions_res.finalized_standalone

                # Hybrid mode: selectively escalate ONLY low-confidence slots to Flash-Lite L2
                if l2_mode == "hybrid" and decisions_res.low_confidence_slots:
                    metric_by_name = {m["name"]: m for m in METRIC_METADATA}
                    esc_tasks = []
                    for mname, target_scope in decisions_res.low_confidence_slots:
                        # Pass ALL harvested candidates to escalated Layer 2 so mis-tagged L1 candidates aren't hidden.
                        cands = harvested_candidates.get(mname, [])
                        if cands and mname in metric_by_name:
                            esc_tasks.append(_finalize_one_metric(
                                metric=metric_by_name[mname],
                                candidates=cands,
                                client=async_client,
                                model=model,
                                cache_name=cache_name,
                                semaphore=semaphore,
                                emit=emit,
                                target_scope=target_scope,
                                fallback_contents=content_to_cache,
                                system_instruction=system_instruction,
                            ))
                    if esc_tasks:
                        emit(f"[Hybrid-L2] Escalating {len(esc_tasks)} low-confidence slot(s) to Flash-Lite L2...")
                        l2_results = await asyncio.gather(*esc_tasks)
                        esc_cons = {r["metric"]: r["finalized"] for r in l2_results if r.get("target_scope") == "Consolidated"}
                        esc_std = {r["metric"]: r["finalized"] for r in l2_results if r.get("target_scope") == "Standalone"}
                        finalized_cons = [esc_cons.get(m["metric_target"], m) for m in finalized_cons]
                        finalized_std = [esc_std.get(m["metric_target"], m) for m in finalized_std]
                if decisions_res.is_standalone_only:
                    _enforce_standalone_only_lock(
                        finalized_cons,
                        finalized_std,
                        decisions_res.has_consolidated_prob,
                        emit=emit,
                    )

        if l2_mode not in ("decisions", "hybrid") or use_flash_l2_fallback:
            l2_tasks = []
            for m in METRIC_METADATA:
                mname = m["name"]
                cands = harvested_candidates.get(mname, [])
                cons_cands = [c for c in cands if c.get("entity_context") in ("Consolidated", "Unclear")]
                std_cands = [c for c in cands if c.get("entity_context") in ("Standalone", "Unclear")]

                if cons_cands:
                    l2_tasks.append(_finalize_one_metric(
                        metric=m, candidates=cons_cands, client=async_client, model=model,
                        cache_name=cache_name, semaphore=semaphore, emit=emit, target_scope="Consolidated",
                        fallback_contents=content_to_cache, system_instruction=system_instruction
                    ))
                if std_cands:
                    l2_tasks.append(_finalize_one_metric(
                        metric=m, candidates=std_cands, client=async_client, model=model,
                        cache_name=cache_name, semaphore=semaphore, emit=emit, target_scope="Standalone",
                        fallback_contents=content_to_cache, system_instruction=system_instruction
                    ))

            l2_results = await asyncio.gather(*l2_tasks) if l2_tasks else []
            l2_cons_map = {res["metric"]: res for res in l2_results if res.get("target_scope") == "Consolidated"}
            l2_std_map = {res["metric"]: res for res in l2_results if res.get("target_scope") == "Standalone"}

            for m in METRIC_METADATA:
                mname = m["name"]
                # Consolidated slot
                if mname in l2_cons_map:
                    f_cons = l2_cons_map[mname].get("finalized", {})
                else:
                    f_cons = FinalizedMetricPOC3(
                        metric_target=mname, final_value=None, winning_candidate=None,
                        rejection_audit_log=["[LAYER 1]: 0 Consolidated candidate mentions found across entire document. Bypassed Layer 2 finalization."]
                    ).model_dump()
                finalized_cons.append(f_cons)
                cons_coverage[mname] = (f_cons.get("final_value") is not None)

                # Standalone slot
                if mname in l2_std_map:
                    f_std = l2_std_map[mname].get("finalized", {})
                else:
                    f_std = FinalizedMetricPOC3(
                        metric_target=mname, final_value=None, winning_candidate=None,
                        rejection_audit_log=["[LAYER 1]: 0 Standalone candidate mentions found across entire document. Bypassed Layer 2 finalization."]
                    ).model_dump()
                finalized_std.append(f_std)
                std_coverage[mname] = (f_std.get("final_value") is not None)

        _apply_post_processing_guards(finalized_cons, "Consolidated", emit=emit)
        _apply_post_processing_guards(finalized_std, "Standalone", emit=emit)
        inline_partA_changes = apply_pure_json_post_cleanup(
            finalized_cons,
            finalized_std,
            harvested_candidates,
            fy_year=doc.fy_year,
        )
        if inline_partA_changes:
            emit(f"[Post-Cleanup] Applied {len(inline_partA_changes)} Part A deterministic adjustment(s).")

        # Recalculate coverage cover dicts
        cons_coverage = {m["metric_target"]: (m.get("final_value") is not None) for m in finalized_cons}
        std_coverage = {m["metric_target"]: (m.get("final_value") is not None) for m in finalized_std}

        total_in = sum(r.get("usage", {}).get("input_tokens", 0) for r in l1_results + l2_results)
        total_out = sum(r.get("usage", {}).get("output_tokens", 0) for r in l1_results + l2_results)
        total_cached = sum(r.get("usage", {}).get("cached_tokens", 0) for r in l1_results + l2_results)

        # Calculate exact true cost based on official gemini-3.1-flash-lite pricing (+ Decisions API if enabled)
        elapsed_seconds = time.time() - t_total
        uncached_in = max(0, total_in - total_cached)

        # Calculate Context Caching Storage Cost ($1.00 / 1M tokens / hour)
        # We assume the base token size of the PDF is roughly the size of a single L1 query's cached tokens.
        # It's held in storage for exactly elapsed_seconds.
        base_tokens = total_cached / len(l1_results + l2_results) if (l1_results + l2_results) else 0
        storage_hours = elapsed_seconds / 3600.0
        cost_storage_usd = (base_tokens / 1_000_000) * 1.00 * storage_hours

        flash_cost_usd = ((uncached_in / 1_000_000) * 0.25) + ((total_cached / 1_000_000) * 0.025) + ((total_out / 1_000_000) * 1.50) + cost_storage_usd
        l0_cost_usd = l0_res.cost_usd if l0_res else 0.0
        l0_tokens_in = l0_res.input_tokens if l0_res else 0
        decisions_cost_usd = (decisions_res.cost_usd if decisions_res else 0.0) + l0_cost_usd
        decisions_tokens_in = (decisions_res.input_tokens if decisions_res else 0) + l0_tokens_in
        cost_usd = flash_cost_usd + decisions_cost_usd
        cost_inr = cost_usd * 95.07

        totals = {
            "l0_prescreen": l0_prescreen,
            "l0_shortlisted_metrics": len(target_metrics_for_l1),
            "l0_probabilities": {k: round(v, 4) for k, v in l0_res.probabilities.items()} if l0_res else {},
            "l2_mode": l2_mode,
            "metrics_total": len(METRIC_METADATA),
            "metrics_found_cons": sum(1 for v in cons_coverage.values() if v),
            "metrics_found_std": sum(1 for v in std_coverage.values() if v),
            "tokens_in": total_in,
            "tokens_out": total_out,
            "tokens_cached_hits": total_cached,
            "decisions_tokens_in": decisions_tokens_in,
            "decisions_cost_usd": round(decisions_cost_usd, 5),
            "decisions_cost_inr": round(decisions_cost_usd * 95.07, 2),
            "l2_escalated_slots": len(l2_results) if l2_mode == "hybrid" else 0,
            "vision_standalone_only": bool(decisions_res.is_standalone_only) if decisions_res else False,
            "page_anchor_escalations": len(decisions_res.page_anchor_mismatches) if decisions_res else 0,
            "total_cost_usd": round(cost_usd, 4),
            "total_cost_inr": round(cost_inr, 2),
            "elapsed_seconds": round(elapsed_seconds, 2),
        }

        emit("\n" + "=" * 70)
        emit("POC3 COMPLETED (DUAL-SCOPE)")
        emit(f"  Consolidated found: {totals['metrics_found_cons']}/{totals['metrics_total']}")
        emit(f"  Standalone found:   {totals['metrics_found_std']}/{totals['metrics_total']}")
        emit(f"  Tokens:             in={total_in:,} out={total_out:,} cached={total_cached:,}")
        emit(f"  Elapsed:            {totals['elapsed_seconds']}s")
        emit("=" * 70)

        return ExtractionResultPOC3(
            company_display=doc.company_display,
            fy_year=doc.fy_year,
            model=model,
            finalized_consolidated_metrics=finalized_cons,
            finalized_standalone_metrics=finalized_std,
            harvested_candidates=harvested_candidates,
            consolidated_coverage=cons_coverage,
            standalone_coverage=std_coverage,
            totals=totals,
        )

    finally:
        t_clean = time.time()
        for c in caches:
            try:
                await asyncio.to_thread(sync_client.caches.delete, name=c.name)
                emit(f"[cleanup] cache deleted: {c.name}")
            except Exception as e:
                emit(f"[cleanup-error] failed to delete cache {c.name}: {e}")
        
        for f in uploaded_files:
            try:
                await asyncio.to_thread(sync_client.files.delete, name=f.name)
                emit(f"[cleanup] uploaded file deleted: {f.name}")
            except Exception as e:
                emit(f"[cleanup-error] failed to delete file {f.name}: {e}")


async def run_extraction_company(
    company_dir: Path | str,
    *,
    model: str = DEFAULT_MODEL,
    concurrency: int = 4,
    force: bool = False,
    out_suffix: str = "_POC3",
    l2_mode: str = "flash",
    decisions_confidence_threshold: float = 0.85,
    l0_prescreen: bool = False,
    l0_threshold: float = 0.15,
) -> list[dict]:
    """Run POC3 extraction over all annual report PDFs in a company directory."""
    company_dir = Path(company_dir).resolve()
    if not company_dir.is_dir():
        raise NotADirectoryError(f"Not a directory: {company_dir}")

    company_name = company_dir.name
    pdfs = sorted([p for p in company_dir.glob("*.pdf") if not p.name.endswith("_audit_pages.pdf")])
    print(f"[{company_name}] Starting batch extraction for {len(pdfs)} PDF(s) in {company_dir}")
    
    tracker.set_batch(pdfs)

    outcomes = []
    for pdf in pdfs:
        t0 = time.time()
        
        # Use out-suffix if provided, default to _POC3
        suffix = out_suffix if out_suffix else "_POC3"
        out_xlsx = pdf.parent / f"{pdf.stem}{suffix}.xlsx"
        out_json = pdf.parent / f"{pdf.stem}{suffix}.json"

        if out_xlsx.exists() and not force:
            print(f"[{company_name}] {pdf.name} -> already exists ({out_xlsx.name}), skipping.")
            tracker.update(pdf, "DONE", "Skipped (Already exists)")
            outcomes.append({"pdf": pdf.name, "status": "skipped_exists"})
            continue

        print(f"\n{'='*70}\n[{company_name}] Processing {pdf.name} (Model: {model})...\n{'='*70}")
        try:
            doc_paths = derive_paths(pdf, company_name=company_name)
            result = await run_extraction(
                doc_paths,
                model=model,
                concurrency=concurrency,
                l2_mode=l2_mode,
                decisions_confidence_threshold=decisions_confidence_threshold,
                l0_prescreen=l0_prescreen,
                l0_threshold=l0_threshold,
            )

            from POC3.export.excel_export import export_to_excel
            export_to_excel(result, out_xlsx)

            with open(out_json, "w", encoding="utf-8") as f:
                json.dump({
                    "company": result.company_display,
                    "fy_year": result.fy_year,
                    "model": result.model,
                    "totals": result.totals,
                    "finalized_metrics": result.finalized_metrics,
                    "harvested_candidates": result.harvested_candidates,
                }, f, indent=2)

            elapsed = round(time.time() - t0, 1)
            found = result.totals.get("metrics_found", 0)
            
            # Auto-cleanup phase on success
            try:
                out_json.unlink(missing_ok=True)
                for f in pdf.parent.glob(f"{pdf.stem}_gs_compressed*.pdf"):
                    f.unlink(missing_ok=True)
            except Exception as e:
                print(f"[Cleanup] Error cleaning up {pdf.name}: {e}")

            tracker.update(pdf, "DONE", f"Found {found}/37 in {elapsed}s")
            
            # Delete the status file itself so only .xlsx remains
            try:
                (pdf.parent / f"{pdf.name}.status").unlink(missing_ok=True)
            except Exception:
                pass

            print(f"[{company_name}] Finished {pdf.name} in {elapsed}s -> saved {out_xlsx.name}")
            outcomes.append({"pdf": pdf.name, "status": "ok", "elapsed_s": elapsed, "found": found})
        except Exception as e:
            elapsed = round(time.time() - t0, 1)
            tracker.update(pdf, "ERROR", f"{type(e).__name__}: {str(e)[:50]}")
            print(f"[{company_name}] FAILED {pdf.name} after {elapsed}s: {type(e).__name__}: {e}")
            outcomes.append({"pdf": pdf.name, "status": "error", "error": str(e), "elapsed_s": elapsed})

    print(f"\n[{company_name}] Batch Complete! Outcomes:")
    for o in outcomes:
        print(f"  - {o['pdf']}: {o['status']} ({o.get('found', '-')}/37 metrics found) [{o.get('elapsed_s', '-')}s]")
    return outcomes


async def run_extraction_from_uri(
    doc: DocPaths3,
    gemini_file_name: str,
    *,
    model: str = DEFAULT_MODEL,
    concurrency: int = 4,
    cache_ttl_seconds: int = 7200,
    progress_callback: Callable[[str], None] | None = None,
) -> ExtractionResultPOC3:
    """
    Variant of run_extraction designed for the Decoupled Architecture.
    Expects the file to already be uploaded (gemini_file_name).
    DOES NOT upload the file, and DOES NOT delete the file in the finally block.
    """
    emit: Callable[[str], None] = progress_callback or print
    async_client = make_async_client()
    sync_client = make_sync_client()

    system_instruction = build_system_instruction(doc.company_display, doc.fy_year)
    cache = None
    t_total = time.time()

    emit("=" * 70)
    emit(f"POC3 (Decoupled Consumer) — {model}")
    emit(f"PDF:        {doc.pdf_path.name}")
    emit(f"Company:    {doc.company_display}   |   FY: {doc.fy_year}")
    emit(f"File URI:   {gemini_file_name}")
    emit("=" * 70)

    try:
        emit(f"[prepare] retrieving pre-uploaded file {gemini_file_name}…")
        uploaded_file = sync_client.files.get(name=gemini_file_name)
        content_to_cache = [uploaded_file]

        t_cache = time.time()
        emit(f"[cache] creating ttl={cache_ttl_seconds}s …")
        cache_name = None
        
        try:
            cache = sync_client.caches.create(
                model=model,
                config=types.CreateCachedContentConfig(
                    contents=content_to_cache,
                    system_instruction=system_instruction,
                    ttl=f"{cache_ttl_seconds}s",
                ),
            )
            cache_name = cache.name
            emit(f"[cache] ready in {time.time() - t_cache:.1f}s — {cache_name}")
        except Exception as e:
            err_msg = str(e)
            if "400" in err_msg and "INVALID_ARGUMENT" in err_msg:
                emit(f"[WARNING] File rejected by Gemini API Context Cache (likely exceeds Token/Size limits). Using fallback direct content mode. Error: {err_msg[:100]}...")
            else:
                raise

        semaphore = asyncio.Semaphore(concurrency)

        # Layer 1: Candidate Harvesting
        emit("\n--- LAYER 1: EXHAUSTIVE CANDIDATE HARVESTING ---")
        l1_tasks = [
            _harvest_one_metric(
                metric=m, client=async_client, model=model,
                cache_name=cache_name, semaphore=semaphore, emit=emit,
                fallback_contents=content_to_cache, system_instruction=system_instruction
            )
            for m in METRIC_METADATA
        ]
        l1_results = await asyncio.gather(*l1_tasks)

        harvested_candidates: dict[str, list[dict]] = {}
        for res in l1_results:
            harvested_candidates[res["metric"]] = res.get("candidates", [])

        # Layer 2: LLM Finalization & Precision Selection (Dual-Scope)
        emit("\n--- LAYER 2: LLM FINALIZATION & PRECISION SELECTION (DUAL-SCOPE) ---")
        l2_tasks = []
        for m in METRIC_METADATA:
            mname = m["name"]
            cands = harvested_candidates.get(mname, [])
            cons_cands = [c for c in cands if c.get("entity_context") in ("Consolidated", "Unclear")]
            std_cands = [c for c in cands if c.get("entity_context") in ("Standalone", "Unclear")]

            if cons_cands:
                l2_tasks.append(_finalize_one_metric(
                    metric=m, candidates=cons_cands, client=async_client, model=model,
                    cache_name=cache_name, semaphore=semaphore, emit=emit, target_scope="Consolidated",
                    fallback_contents=content_to_cache, system_instruction=system_instruction
                ))
            if std_cands:
                l2_tasks.append(_finalize_one_metric(
                    metric=m, candidates=std_cands, client=async_client, model=model,
                    cache_name=cache_name, semaphore=semaphore, emit=emit, target_scope="Standalone",
                    fallback_contents=content_to_cache, system_instruction=system_instruction
                ))

        l2_results = await asyncio.gather(*l2_tasks) if l2_tasks else []
        l2_cons_map = {res["metric"]: res for res in l2_results if res.get("target_scope") == "Consolidated"}
        l2_std_map = {res["metric"]: res for res in l2_results if res.get("target_scope") == "Standalone"}

        finalized_cons: list[dict] = []
        finalized_std: list[dict] = []
        
        for m in METRIC_METADATA:
            mname = m["name"]
            # Consolidated slot
            if mname in l2_cons_map:
                f_cons = l2_cons_map[mname].get("finalized", {})
            else:
                f_cons = FinalizedMetricPOC3(
                    metric_target=mname, final_value=None, winning_candidate=None,
                    rejection_audit_log=["[LAYER 1]: 0 Consolidated candidate mentions found across entire document. Bypassed Layer 2 finalization."]
                ).model_dump()
            finalized_cons.append(f_cons)

            # Standalone slot
            if mname in l2_std_map:
                f_std = l2_std_map[mname].get("finalized", {})
            else:
                f_std = FinalizedMetricPOC3(
                    metric_target=mname, final_value=None, winning_candidate=None,
                    rejection_audit_log=["[LAYER 1]: 0 Standalone candidate mentions found across entire document. Bypassed Layer 2 finalization."]
                ).model_dump()
            finalized_std.append(f_std)

        _apply_post_processing_guards(finalized_cons, "Consolidated", emit=emit)
        _apply_post_processing_guards(finalized_std, "Standalone", emit=emit)
        inline_partA_changes = apply_pure_json_post_cleanup(
            finalized_cons,
            finalized_std,
            harvested_candidates,
            fy_year=doc.fy_year,
        )
        if inline_partA_changes:
            emit(f"[Post-Cleanup] Applied {len(inline_partA_changes)} Part A deterministic adjustment(s).")

        cons_coverage = {m["metric_target"]: (m.get("final_value") is not None) for m in finalized_cons}
        std_coverage = {m["metric_target"]: (m.get("final_value") is not None) for m in finalized_std}

        total_in = sum(r.get("usage", {}).get("input_tokens", 0) for r in l1_results + l2_results)
        total_out = sum(r.get("usage", {}).get("output_tokens", 0) for r in l1_results + l2_results)
        total_cached = sum(r.get("usage", {}).get("cached_tokens", 0) for r in l1_results + l2_results)

        totals = {
            "metrics_total": len(METRIC_METADATA),
            "metrics_found_cons": sum(1 for v in cons_coverage.values() if v),
            "metrics_found_std": sum(1 for v in std_coverage.values() if v),
            "tokens_in": total_in,
            "tokens_out": total_out,
            "tokens_cached_hits": total_cached,
            "elapsed_seconds": round(time.time() - t_total, 2),
        }

        emit("\n" + "=" * 70)
        emit("POC3 CONSUMER COMPLETED")
        emit(f"  Consolidated found: {totals['metrics_found_cons']}/{totals['metrics_total']}")
        emit(f"  Standalone found:   {totals['metrics_found_std']}/{totals['metrics_total']}")
        emit(f"  Tokens:             in={total_in:,} out={total_out:,} cached={total_cached:,}")
        emit(f"  Elapsed:            {totals['elapsed_seconds']}s")
        emit("=" * 70)

        return ExtractionResultPOC3(
            company_display=doc.company_display,
            fy_year=doc.fy_year,
            model=model,
            finalized_consolidated_metrics=finalized_cons,
            finalized_standalone_metrics=finalized_std,
            harvested_candidates=harvested_candidates,
            consolidated_coverage=cons_coverage,
            standalone_coverage=std_coverage,
            totals=totals,
        )

    finally:
        # ONLY delete the cache! The Janitor service owns the uploaded file lifecycle.
        if cache is not None:
            try:
                sync_client.caches.delete(name=cache.name)
                emit(f"[cleanup] cache deleted: {cache.name}")
            except Exception as e:
                emit(f"[cleanup] cache delete failed: {e!r}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run POC3 Two-Stage Extractor on a PDF or Directory.")
    parser.add_argument("--pdf", required=False, help="Path to PDF file")
    parser.add_argument("--company-dir", required=False, help="Path to company folder containing PDFs")
    parser.add_argument("--company", required=False, help="Company display name")
    parser.add_argument("--year", required=False, help="Target FY year (e.g. FY14)")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Gemini model name")
    parser.add_argument("--concurrency", type=int, default=4, help="Semaphore concurrency limit")
    parser.add_argument("--force", action="store_true", help="Overwrite existing workbooks")
    parser.add_argument("--out-suffix", required=False, default="_POC3", help="Suffix for output files (default: _POC3)")
    parser.add_argument("--l2-mode", choices=["flash", "decisions", "hybrid"], default="flash", help="Layer 2 verification backend: flash (default), decisions (gemini-decision-1), or hybrid (decisions + low-confidence flash escalation)")
    parser.add_argument("--decisions-threshold", type=float, default=0.85, help="Confidence threshold for hybrid L2 escalation (default: 0.85)")
    parser.add_argument("--l0-prescreen", action="store_true", help="Enable Layer 0 Decisions API presence pre-screening (prunes ~72%% of Layer 1 calls)")
    parser.add_argument("--l0-threshold", type=float, default=0.15, help="Probability threshold for Layer 0 presence pre-screening (default: 0.15)")
    args = parser.parse_args()

    if args.company_dir:
        asyncio.run(run_extraction_company(
            args.company_dir,
            model=args.model,
            concurrency=args.concurrency,
            force=args.force,
            out_suffix=args.out_suffix,
            l2_mode=args.l2_mode,
            decisions_confidence_threshold=args.decisions_threshold,
            l0_prescreen=args.l0_prescreen,
            l0_threshold=args.l0_threshold,
        ))
    elif args.pdf:
        if not args.company or not args.year:
            parser.error("--company and --year are required when using --pdf")
        pdf_p = Path(args.pdf).resolve()
        if not pdf_p.exists():
            print(f"Error: PDF not found at {pdf_p}")
            _sys.exit(1)

        doc_paths = derive_paths(pdf_p, company_name=args.company, fy_override=args.year)
        result = asyncio.run(run_extraction(
            doc_paths,
            model=args.model,
            concurrency=args.concurrency,
            l2_mode=args.l2_mode,
            decisions_confidence_threshold=args.decisions_threshold,
            l0_prescreen=args.l0_prescreen,
            l0_threshold=args.l0_threshold,
        ))

        suffix = args.out_suffix if args.out_suffix else "_POC3"
        out_xlsx = pdf_p.parent / f"{pdf_p.stem}{suffix}.xlsx"
        out_json = pdf_p.parent / f"{pdf_p.stem}{suffix}.json"

        try:
            from POC3.export.excel_export import export_to_excel
            export_to_excel(result, out_xlsx)
            print(f"Excel saved to {out_xlsx}")
        except Exception as e:
            print(f"Failed to save Excel: {e}")

        with open(out_json, "w", encoding="utf-8") as f:
            json.dump({
                "company": result.company_display,
                "fy_year": result.fy_year,
                "model": result.model,
                "totals": result.totals,
                "finalized_metrics": result.finalized_metrics,
                "harvested_candidates": result.harvested_candidates,
            }, f, indent=2)
        print(f"JSON saved to {out_json}")
    else:
        parser.error("Either --pdf or --company-dir must be specified")

