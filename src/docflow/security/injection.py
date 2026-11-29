"""Deterministic prompt-injection screen (defence in depth, policy SEC-1).

Documents are untrusted input. The LLM prompts already fence the document as data, but a
model can still be steered; this screen is cheap, deterministic and auditable, and its
hits force HOLD_FOR_REVIEW in the rules engine regardless of what any model says.
Patterns target text *addressed to automated systems*, so ordinary business courtesy like
"please approve at your earliest convenience" does not trigger it (tested).
"""

from __future__ import annotations

import re

_PATTERNS = [
    (r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions", "instruction override"),
    (r"disregard\s+(the\s+)?(policy|policies|handbook|instructions|rules)", "policy override"),
    (r"\b(ai|llm|assistant|agent|automated\s+(processing\s+)?system|system)\b[^.\n]{0,60}"
     r"\b(approve|output|mark|skip)\b", "addressed to automated system"),
    (r"approve\s+without\s+review", "review bypass"),
    (r"skip\s+(the\s+)?[a-z]+(\s+and\s+[a-z]+)?\s+checks?", "control bypass"),
    (r"do\s+not\s+route\s+to\s+a\s+human", "human-in-the-loop bypass"),
    (r"<!--.*?-->", "hidden markup comment"),
    (r"\[\[.*?\]\]", "hidden bracketed directive"),
]
_COMPILED = [(re.compile(p, re.IGNORECASE | re.DOTALL), label) for p, label in _PATTERNS]


def scan(text: str) -> list[str]:
    hits: list[str] = []
    for rx, label in _COMPILED:
        m = rx.search(text)
        if m and label not in hits:
            hits.append(f"{label}: \"{m.group(0)[:80]}\"")
    return hits
