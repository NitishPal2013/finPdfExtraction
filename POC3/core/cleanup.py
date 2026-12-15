"""
100% Pure-JSON deterministic recovery & cleanup rules for POC3.

Strictly ZERO PyMuPDF (`fitz`) and ZERO PDF file reads: operates exclusively on
finalized metric lists, harvested candidates, rejection logs, and metadata.
Used both post-hoc on Phase 1 JSON deliverables (`apply_phase1_cleanup.py`)
and inline at the end of Layer 2 in `POC3/core/extractor.py`.
"""
from __future__ import annotations

import copy
import re
from typing import Any

_DISQUAL_RE = re.compile(
    r"(pbt|profit before tax|segment|per[\s-]share|margin instead|not ebit|not ebitda|"
    r"does not explicitly disclose|percentage)",
    re.I,
)
_EXPLICIT_ADJ_RE = re.compile(
    r"\b(adjusted|normalized|normalised|underlying|pro[\s-]?forma|excluding|ex[\s-]?one[\s-]?off|one[\s-]?time)\b",
    re.I,
)
_BOILERPLATE_EXC_RE = re.compile(r"\bbefore\b[^.\n]*\bexceptional\b", re.I)
_PPOP_KW_RE = re.compile(r"\b(ppop|pre[\s-]?provision|before\s+provisions?)\b", re.I)
_PER_SHARE_RE = re.compile(r"\b(per\s+(?:ordinary\s+|equity\s+)?share|cash\s+eps|ceps)\b", re.I)
_CARO_2016_YEARS = frozenset({"FY16", "FY17", "FY18", "FY19", "FY20"})
_CARO_KEYWORDS = ("caro", "auditor", "annexure", "clause (x", "paragraph 3", "accumulated loss")


def _is_statutory_pbt_verbatim(text: str) -> bool:
    """Return True if verbatim text represents statutory Profit Before Tax (PBT) rather than EBIT/EBITDA."""
    if not text:
        return False
    low = text.lower()
    if re.search(r"\b(?:ebitda|ebidta|pbitda|ebit|pbit)\b", low) and "before tax" not in low and "pbt" not in low:
        return False
    pbt_trigger = ("before exceptional" in low or "before tax" in low or "profit before tax" in low)
    addbacks = ("depreciation", "interest", "finance", "amortisation", "amortization")
    return pbt_trigger and not any(ab in low for ab in addbacks)


def _parse_num(v: Any) -> float | None:
    if v is None or isinstance(v, bool):
        return None
    s = str(v).strip()
    if not s or s.upper() in ("NONE", "N/A", "NOT_INCURRED", "INCURRED", "TRUE", "FALSE", "NOT_FOUND"):
        return None
    neg = False
    if s.startswith("(") and s.endswith(")"):
        neg = True
        s = s[1:-1].strip()
    s = re.sub(r"[₹$,%\s]|cr\.?|crores?|mn|millions?|lacs?|lakhs?", "", s, flags=re.I)
    s = s.replace(",", "").strip()
    m = re.search(r"[-+]?\d+(?:\.\d+)?", s)
    if not m:
        return None
    val = float(m.group(0))
    return -abs(val) if neg else val


def _nums_equiv(a: Any, b: Any) -> tuple[bool, str]:
    """Check if two numeric values match (exact, <=0.2% rounding, or 100x Lakhs<->Crores)."""
    na, nb = _parse_num(a), _parse_num(b)
    if na is None or nb is None:
        return False, ""
    if na == nb:
        return True, "exact"
    denom = max(abs(na), abs(nb), 1e-9)
    if abs(na - nb) / denom <= 0.002:
        return True, "round(~0.2%)"
    for ratio_label, factor in (("100x", 100.0), ("0.01x", 0.01)):
        scaled = na * factor
        if abs(scaled - nb) / max(abs(scaled), abs(nb), 1e-9) <= 0.002:
            return True, f"scale({ratio_label})"
    return False, ""


def _cand_from_harvested_on_page(
    cands: list[dict],
    page: int,
    scope_name: str,
    require_non_pbt: bool = False,
    reject_margin_pct: bool = False,
) -> dict | None:
    """Pick the matching harvested candidate on `page`, preferring exact `entity_context`."""
    matches = []
    for c in cands:
        if c.get("page_number") != page:
            continue
        raw_val = str(c.get("current_year_value") or "")
        if _parse_num(raw_val) is None:
            continue
        verb = c.get("verbatim_source_text", "") or ""
        if require_non_pbt and _is_statutory_pbt_verbatim(verb):
            continue
        if reject_margin_pct and ("%" in raw_val or "%" in verb or re.search(r"\bmargin\b", verb, re.I)):
            continue
        matches.append(c)
    if not matches:
        return None
    for c in matches:
        if str(c.get("entity_context", "")).strip().lower() == scope_name.lower():
            return c
    return matches[0]


def _extract_fy_short(fy_year: str | None, stem: str = "") -> str:
    fy = str(fy_year or "")
    m = re.search(r"FY\s*(\d{2})", fy, re.I)
    if m:
        return f"FY{m.group(1)}"
    m2 = re.search(r"(\d{2})(?:_POC3)?$", stem)
    return f"FY{m2.group(1)}" if m2 else fy


def _append_log(item: dict, entry: str) -> None:
    if not isinstance(item.get("rejection_audit_log"), list):
        item["rejection_audit_log"] = []
    item["rejection_audit_log"].append(entry)


def apply_pure_json_post_cleanup(
    cons_list: list[dict],
    std_list: list[dict],
    harvested: dict[str, list[dict]],
    fy_year: str,
    stem: str = "",
    notes: dict[str, Any] | None = None,
) -> list[dict]:
    """
    Mutate `cons_list` and `std_list` in place applying the 5 verified pure-JSON
    recovery & anti-hallucination rules. Returns list of slot change records.
    """
    changes: list[dict] = []
    cons_map = {m["metric_target"]: m for m in cons_list}
    std_map = {m["metric_target"]: m for m in std_list}

    # ── Fix 1: PBT Firewall False-Kill Recovery ──────────────────────────────
    for scope_name, m_map in (("Consolidated", cons_map), ("Standalone", std_map)):
        for mname in ("EBITDA", "EBIT", "Adjusted EBITDA", "Adjusted EBIT"):
            item = m_map.get(mname)
            if not item or item.get("final_value") is not None:
                continue
            logs = item.get("rejection_audit_log") or []
            log_joined = "\n".join(str(x) for x in logs)
            if "[CLEARED Fix " in log_joined:
                continue
            if "[ACCEPTED Winner" in log_joined and "[REJECTED via Deterministic Python Rule]" in log_joined:
                m_pg = re.search(r"\[ACCEPTED Winner on Page (\d+)\]", log_joined)
                if m_pg:
                    acc_pg = int(m_pg.group(1))
                    cand = _cand_from_harvested_on_page(
                        harvested.get(mname, []),
                        acc_pg,
                        scope_name,
                        require_non_pbt=True,
                        reject_margin_pct=True,
                    )
                    if cand is not None:
                        item["final_value"] = str(cand["current_year_value"])
                        item["winning_candidate"] = dict(cand)
                        _append_log(
                            item,
                            f"[RECOVERED Fix 1 - PBT Firewall False-Kill]: Restored '{cand['current_year_value']}' on p.{acc_pg} (verbatim was non-PBT).",
                        )
                        changes.append({
                            "rule": "Fix 1 (PBT False-Kill)",
                            "scope": scope_name,
                            "metric": mname,
                            "before": None,
                            "after": item["final_value"],
                            "detail": f"Restored from p.{acc_pg}: {cand.get('verbatim_source_text', '')[:70]!r}",
                        })

    # ── Fix 2: Pure-JSON Split-Brain Scope Deadlock Recovery ─────────────────
    for mname, cands in harvested.items():
        if not cands:
            continue
        c_item = cons_map.get(mname)
        s_item = std_map.get(mname)
        if not c_item or not s_item:
            continue
        if c_item.get("final_value") is not None or s_item.get("final_value") is not None:
            continue

        c_log_list = [str(x) for x in (c_item.get("rejection_audit_log") or [])]
        s_log_list = [str(x) for x in (s_item.get("rejection_audit_log") or [])]
        c_logs = "\n".join(c_log_list)
        s_logs = "\n".join(s_log_list)
        if "[CLEARED Fix " in c_logs or "[CLEARED Fix " in s_logs:
            continue

        matched_recovery = None
        for idx, cand in enumerate(cands):
            val = cand.get("current_year_value")
            pg = cand.get("page_number")
            if _parse_num(val) is None or not isinstance(pg, int):
                continue
            verb = cand.get("verbatim_source_text", "") or ""
            if mname in ("EBITDA", "EBIT", "Adjusted EBITDA", "Adjusted EBIT") and _is_statutory_pbt_verbatim(verb):
                continue

            # Case A: Cons log has Decisions pred_scope=Standalone; Std log rejected Page pg citing Consolidated
            m_dec_cons = re.search(
                rf"\[CAND_{idx} REJECTED \(Consolidated\)\]:[^\n]*pred_scope=(Standalone)\b[^\n]*P\(valid\)=([0-9.]+)",
                c_logs,
            )
            if m_dec_cons:
                p_valid = float(m_dec_cons.group(2))
                std_pg_lines = [ln for ln in s_log_list if re.search(rf"Page {pg}\b", ln)]
                std_scope_rej = any("consolidated" in ln.lower() for ln in std_pg_lines)
                std_clean = bool(std_pg_lines) and not any(_DISQUAL_RE.search(ln) for ln in std_pg_lines)
                if std_scope_rej and std_clean:
                    matched_recovery = (
                        cand,
                        "Standalone",
                        f"pred_scope=Standalone (P(valid)={p_valid:.2f}) while Std Flash-Lite L2 on p.{pg} cited Consolidated",
                    )
                    break

            # Case B: Std log has Decisions pred_scope=Consolidated; Cons log rejected Page pg citing Standalone
            m_dec_std = re.search(
                rf"\[CAND_{idx} REJECTED \(Standalone\)\]:[^\n]*pred_scope=(Consolidated)\b[^\n]*P\(valid\)=([0-9.]+)",
                s_logs,
            )
            if m_dec_std:
                p_valid = float(m_dec_std.group(2))
                cons_pg_lines = [ln for ln in c_log_list if re.search(rf"Page {pg}\b", ln)]
                cons_scope_rej = any("standalone" in ln.lower() for ln in cons_pg_lines)
                cons_clean = bool(cons_pg_lines) and not any(_DISQUAL_RE.search(ln) for ln in cons_pg_lines)
                if cons_scope_rej and cons_clean:
                    matched_recovery = (
                        cand,
                        "Consolidated",
                        f"pred_scope=Consolidated (P(valid)={p_valid:.2f}) while Cons Flash-Lite L2 on p.{pg} cited Standalone",
                    )
                    break

        if matched_recovery is not None:
            cand, chosen_scope, reason = matched_recovery
            pg = cand["page_number"]
            target_item = std_map[mname] if chosen_scope == "Standalone" else cons_map[mname]
            target_item["final_value"] = str(cand["current_year_value"])
            target_item["winning_candidate"] = dict(cand)
            _append_log(
                target_item,
                f"[RECOVERED Fix 2 - Pure-JSON Split-Brain Deadlock]: Assigned to {chosen_scope} ({reason}).",
            )
            changes.append({
                "rule": "Fix 2 (Split-Brain Deadlock)",
                "scope": chosen_scope,
                "metric": mname,
                "before": None,
                "after": target_item["final_value"],
                "detail": f"p.{pg} | {reason}",
            })

    # ── Fix 3: EBITDA == Adjusted EBITDA & EBIT == Adjusted EBIT ─────────────
    for scope_name, m_map in (("Consolidated", cons_map), ("Standalone", std_map)):
        for plain_k, adj_k in (("EBITDA", "Adjusted EBITDA"), ("EBIT", "Adjusted EBIT")):
            p_item = m_map.get(plain_k)
            a_item = m_map.get(adj_k)
            if not p_item or not a_item:
                continue
            pv, av = p_item.get("final_value"), a_item.get("final_value")
            if pv is not None and av is not None:
                eq, how = _nums_equiv(pv, av)
                if eq:
                    p_verb = ((p_item.get("winning_candidate") or {}).get("verbatim_source_text") or "")
                    a_verb = ((a_item.get("winning_candidate") or {}).get("verbatim_source_text") or "")
                    if _EXPLICIT_ADJ_RE.search(p_verb) and not _BOILERPLATE_EXC_RE.search(p_verb):
                        p_item["final_value"] = None
                        p_item["winning_candidate"] = None
                        _append_log(
                            p_item,
                            f"[CLEARED Fix 3]: Plain {plain_k} was sourced from an explicit Adjusted line matching {adj_k} ({how}).",
                        )
                        changes.append({
                            "rule": f"Fix 3 ({plain_k}=={adj_k} -> Clear Plain)",
                            "scope": scope_name,
                            "metric": plain_k,
                            "before": pv,
                            "after": None,
                            "detail": f"matches {adj_k}={av} ({how}); plain verbatim is Adjusted: {p_verb[:60]!r}",
                        })
                    else:
                        a_is_boilerplate = bool(_BOILERPLATE_EXC_RE.search(a_verb)) and not bool(_EXPLICIT_ADJ_RE.search(a_verb))
                        should_clear_adj = (not _EXPLICIT_ADJ_RE.search(a_verb)) or a_is_boilerplate or (how == "round(~0.2%)")
                        if should_clear_adj:
                            a_item["final_value"] = None
                            a_item["winning_candidate"] = None
                            _append_log(
                                a_item,
                                f"[CLEARED Fix 3]: {adj_k} ({av}) duplicates {plain_k} ({pv}, {how}) without distinct adjustment.",
                            )
                            changes.append({
                                "rule": f"Fix 3 ({plain_k}=={adj_k} -> Clear Adj)",
                                "scope": scope_name,
                                "metric": adj_k,
                                "before": av,
                                "after": None,
                                "detail": f"matches {plain_k}={pv} ({how}) | verb={a_verb[:60]!r}",
                            })
            if notes is not None:
                p_now, a_now = p_item.get("final_value"), a_item.get("final_value")
                if a_now is not None:
                    a_verb = ((a_item.get("winning_candidate") or {}).get("verbatim_source_text") or "")
                    if _BOILERPLATE_EXC_RE.search(a_verb) and not _EXPLICIT_ADJ_RE.search(a_verb):
                        notes.setdefault("boilerplate_adj_kept", []).append(
                            f"{scope_name} {adj_k}={a_now} (vs {plain_k}={p_now}) verb={a_verb[:70]!r}"
                        )

    # ── Fix 4A: Non-Bank PPOP Cleanup ────────────────────────────────────────
    for scope_name, m_map in (("Consolidated", cons_map), ("Standalone", std_map)):
        item = m_map.get("PPOP")
        if item and item.get("final_value") is not None:
            w = item.get("winning_candidate") or {}
            text = f"{w.get('verbatim_source_text', '')} {w.get('table_or_section', '')}"
            if not _PPOP_KW_RE.search(text):
                old = item["final_value"]
                item["final_value"] = None
                item["winning_candidate"] = None
                _append_log(
                    item,
                    "[CLEARED Fix 4A - Non-Bank PPOP Guard]: Source label lacks PPOP / Pre-Provision Operating Profit wording.",
                )
                changes.append({
                    "rule": "Fix 4A (Non-Bank PPOP)",
                    "scope": scope_name,
                    "metric": "PPOP",
                    "before": old,
                    "after": None,
                    "detail": f"verb={w.get('verbatim_source_text', '')[:60]!r}",
                })

    # ── Fix 4B: Per-Share Cash Earnings Cleanup ──────────────────────────────
    for scope_name, m_map in (("Consolidated", cons_map), ("Standalone", std_map)):
        item = m_map.get("Cash Earnings")
        if item and item.get("final_value") is not None:
            w = item.get("winning_candidate") or {}
            text = f"{w.get('verbatim_source_text', '')} {w.get('table_or_section', '')}"
            if _PER_SHARE_RE.search(text):
                old = item["final_value"]
                item["final_value"] = None
                item["winning_candidate"] = None
                _append_log(
                    item,
                    "[CLEARED Fix 4B - Per-Share Cash Earnings Guard]: Candidate is Cash EPS (per share), not aggregate Cash Earnings.",
                )
                changes.append({
                    "rule": "Fix 4B (Per-Share Cash Earnings)",
                    "scope": scope_name,
                    "metric": "Cash Earnings",
                    "before": old,
                    "after": None,
                    "detail": f"verb={w.get('verbatim_source_text', '')[:60]!r}",
                })

    # ── Fix 5: Pure-JSON CARO 2016 (FY16-FY20) Cash Loss Hallucination Guard ──
    fy_short = _extract_fy_short(fy_year, stem)
    if fy_short in _CARO_2016_YEARS:
        for scope_name, m_map in (("Consolidated", cons_map), ("Standalone", std_map)):
            for mname in ("Cash Loss", "Cash Loss Incurrence Status"):
                item = m_map.get(mname)
                if not item or item.get("final_value") is None:
                    continue
                w = item.get("winning_candidate") or {}
                pg = w.get("page_number")
                verb = (w.get("verbatim_source_text") or "").lower()
                sec = (w.get("table_or_section") or "").lower()
                flog = (w.get("forensic_reasoning_log") or "").lower()
                sproof = (w.get("scope_conviction_proof") or "").lower()
                meta = " ".join([sec, flog, sproof, verb])
                if any(k in meta for k in _CARO_KEYWORDS):
                    old = item["final_value"]
                    item["final_value"] = None
                    item["winning_candidate"] = None
                    _append_log(
                        item,
                        f"[CLEARED Fix 5 - Pure-JSON CARO 2016 Hallucination]: {fy_short} falls under CARO 2016 (no cash-loss clause), yet sourced from Auditor's Report/CARO (p.{pg}).",
                    )
                    changes.append({
                        "rule": "Fix 5 (CARO 2016 Hallucination)",
                        "scope": scope_name,
                        "metric": mname,
                        "before": old,
                        "after": None,
                        "detail": f"{fy_short} p.{pg} | sec={w.get('table_or_section', '')[:50]!r}",
                    })

    return changes


def apply_pure_json_cleanup(data: dict, stem: str = "") -> tuple[dict, list[dict], dict]:
    """Deep-copy `data`, run `apply_pure_json_post_cleanup`, update client-safe counts, and return `(cleaned, changes, notes)`."""
    out = copy.deepcopy(data)
    notes: dict[str, Any] = {}
    cons_list = out.get("finalized_consolidated_metrics", [])
    std_list = out.get("finalized_standalone_metrics", [])
    harvested = out.get("harvested_candidates", {})

    changes = apply_pure_json_post_cleanup(
        cons_list,
        std_list,
        harvested,
        fy_year=str(out.get("fy_year") or ""),
        stem=stem,
        notes=notes,
    )

    if isinstance(out.get("totals"), dict):
        out["totals"]["metrics_found_cons"] = sum(1 for m in cons_list if m.get("final_value") is not None)
        out["totals"]["metrics_found_std"] = sum(1 for m in std_list if m.get("final_value") is not None)

    return out, changes, notes
