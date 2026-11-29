"""Deterministic groundedness verifier for recommendation memos.

A statement is *supported* when it cites at least one clause, every cited clause is one the
model was actually given, and every number in it appears in the evidence (document, extracted
fields, check details, tool outputs, cited clause text). Numbers are where LLM memos
hallucinate in finance workflows ("exceeds the USD 7,500 limit" when the limit is 5,000), so
they are verified exactly rather than judged by another model.
"""

from __future__ import annotations

import json
import re
from typing import Any

from docflow.domain.models import CheckResult, CheckStatus, GroundingReport, Recommendation

_CLAUSE = re.compile(r"\b[A-Z]{2,4}-\d+\b")
# identifiers mixing letters and digits (PO-450123, E-1042, CC-120, INV/2026/123, C-2023-101, GB123..)
_IDENT = re.compile(r"\b(?=[\w/.-]*[A-Za-z])(?=[\w/.-]*\d)[\w/-]+(?:\.[A-Za-z]\w*)*\b")
_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
_NUM = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?")


def _numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def _statement_numbers(text: str) -> list[str]:
    t = _CLAUSE.sub(" ", text)
    t = _ISO_DATE.sub(lambda m: m.group(0).replace("-", " "), t)
    t = _IDENT.sub(" ", t)
    return [m.group(0) for m in _NUM.finditer(t)]


def evidence_numbers(*sources: Any) -> set[float]:
    nums: set[float] = set()
    for s in sources:
        text = s if isinstance(s, str) else json.dumps(s, default=str)
        # EU formatted amounts in documents ("4.800,00") -> 4800.00
        text = re.sub(r"\b(\d{1,3}(?:\.\d{3})+),(\d{2})\b", lambda m: m.group(1).replace(".", "") + "." + m.group(2),
                      text)
        for n in _numbers(text):
            nums.update({n, round(n, 2), round(n, 1), float(round(n))})
    return nums


def _grounded_number(token: str, evidence: set[float]) -> bool:
    try:
        n = float(token.replace(",", ""))
    except ValueError:
        return True
    if n in evidence:
        return True
    return any(abs(n - e) <= 0.011 for e in evidence)


def verify(rec: Recommendation, checks: list[CheckResult], allowed_clauses: set[str],
           evidence: set[float]) -> GroundingReport:
    rep = GroundingReport()
    cited: set[str] = set()
    for reason in rec.reasons:
        rep.statements += 1
        cits = [c.strip().upper() for c in reason.citations]
        rep.citations += len(cits)
        valid = [c for c in cits if c in allowed_clauses]
        rep.valid_citations += len(valid)
        rep.invalid_citations += [c for c in cits if c not in allowed_clauses]
        cited.update(valid)
        bad_nums = [n for n in _statement_numbers(reason.statement) if not _grounded_number(n, evidence)]
        rep.ungrounded_numbers += bad_nums
        if valid and len(valid) == len(cits) and not bad_nums:
            rep.supported_statements += 1
    summary_bad = [n for n in _statement_numbers(rec.summary) if not _grounded_number(n, evidence)]
    if summary_bad:
        rep.ungrounded_numbers += summary_bad
        rep.supported_statements = min(rep.supported_statements, max(rep.statements - 1, 0))
    triggered = {c.clause_id for c in checks if c.outcome_action is not None
                 and c.status in (CheckStatus.FAIL, CheckStatus.MISSING_EVIDENCE)}
    rep.failed_checks_uncited = sorted(triggered - cited)
    return rep


def problems(rep: GroundingReport) -> list[str]:
    out = []
    if rep.statements == 0:
        out.append("The memo has no reasons.")
    if rep.invalid_citations:
        out.append(f"Invalid clause ids cited (not in ALLOWED_CLAUSES): {sorted(set(rep.invalid_citations))}.")
    if rep.ungrounded_numbers:
        out.append(f"Numbers not found in the evidence: {sorted(set(rep.ungrounded_numbers))}. Use only numbers "
                   "that appear verbatim in the evidence.")
    if rep.failed_checks_uncited:
        out.append(f"Triggered checks not explained/cited: {rep.failed_checks_uncited}.")
    uncited = rep.statements - rep.supported_statements
    if uncited and not (rep.invalid_citations or rep.ungrounded_numbers):
        out.append("Every reason needs at least one valid clause citation.")
    return out
