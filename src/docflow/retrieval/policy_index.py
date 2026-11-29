"""Policy retrieval with LangChain: clause-level splitting + BM25 ranking.

Why LangChain here (and not in the agent loop): its value is the ingestion/retrieval
ecosystem - loaders, splitters, retrievers with a uniform interface - so swapping BM25
for a hybrid BM25 + Azure AI Search vector retriever is a one-line change.

Why BM25 instead of embeddings + a vector DB: the corpus is ~35 short clauses written in
precise compliance vocabulary ("duplicate", "sanctions", "segregation of duties"), and
queries reuse that vocabulary. Lexical ranking is exact, deterministic, explainable to an
auditor, needs no embedding calls and no extra infrastructure. `evals.retrieval` measures
recall@k so this choice is backed by a number, not a preference.
"""

from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from langchain_community.retrievers import BM25Retriever
from langchain_core.documents import Document
from langchain_text_splitters import MarkdownHeaderTextSplitter

from docflow.config import DATA_DIR

POLICY_PATH = DATA_DIR / "policies" / "policy_handbook.md"
_CLAUSE_RE = re.compile(r"^([A-Z]{2,4}-\d+)\s+(.*)$")
_STOP = {"the", "a", "an", "of", "to", "and", "or", "for", "in", "on", "is", "be", "must", "with", "by", "are",
         "that", "this", "any", "from", "as", "at", "it", "its", "than", "which", "may", "not"}


def _tokenize(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", text.lower())
    # light stemming so "invoices"~"invoice", "approved"~"approve"
    out = []
    for t in toks:
        if t in _STOP:
            continue
        for suf in ("ing", "ed", "es", "s"):
            if len(t) > 4 and t.endswith(suf):
                t = t[: -len(suf)]
                break
        out.append(t)
    return out


def load_clauses(path: Path = POLICY_PATH) -> list[Document]:
    splitter = MarkdownHeaderTextSplitter(headers_to_split_on=[("##", "section"), ("###", "clause")],
                                          strip_headers=True)
    docs = []
    for d in splitter.split_text(path.read_text(encoding="utf-8")):
        header = d.metadata.get("clause")
        if not header:
            continue
        m = _CLAUSE_RE.match(header)
        if not m:
            continue
        clause_id, title = m.groups()
        text = " ".join(d.page_content.split())
        # index the title and section with the body so short keyword queries hit the right clause
        docs.append(Document(page_content=f"{title}. {text}",
                             metadata={"clause_id": clause_id, "title": title, "section": d.metadata["section"],
                                       "text": text}))
    return docs


class PolicyIndex:
    def __init__(self, docs: list[Document]) -> None:
        self.docs = docs
        self.by_id = {d.metadata["clause_id"]: d for d in docs}
        self.retriever = BM25Retriever.from_documents(docs, preprocess_func=_tokenize, k=4)

    def search(self, query: str, top_k: int = 4) -> list[dict[str, str]]:
        hits: list[Document] = []
        # explicit clause ids in the query are honoured first (e.g. "AP-4 duplicate")
        for cid in re.findall(r"\b[A-Z]{2,4}-\d+\b", query.upper()):
            if cid in self.by_id and self.by_id[cid] not in hits:
                hits.append(self.by_id[cid])
        self.retriever.k = top_k
        for d in self.retriever.invoke(query):
            if d not in hits:
                hits.append(d)
        return [self.as_dict(d) for d in hits[:top_k]]

    def get(self, clause_id: str) -> dict[str, str] | None:
        d = self.by_id.get(clause_id.upper())
        return self.as_dict(d) if d else None

    @staticmethod
    def as_dict(d: Document) -> dict[str, str]:
        return {"clause_id": d.metadata["clause_id"], "title": d.metadata["title"], "text": d.metadata["text"]}


@lru_cache
def get_policy_index() -> PolicyIndex:
    return PolicyIndex(load_clauses())
