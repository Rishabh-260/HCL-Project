"""Scope current documents before ranking their passages."""

import re
from datetime import timedelta

from sklearn.feature_extraction.text import TfidfVectorizer

from .model import Dataset, Document, Key


def applicable(data: Dataset, key: Key):
    product, site = key
    suppliers = {r.supplier for r in data.receipts if r.key[0] == product}
    products, sites = map(set, zip(*data.history))
    matches = []
    for doc in data.documents:
        tags = set(doc.tags)
        if tags & products and product not in tags:
            continue
        if tags & sites and site not in tags:
            continue
        # Product-specific offers may come from a supplier with no PO history.
        if tags == {"ALL"} or product in tags or tags <= {site} | suppliers:
            matches.append(doc)
    return tuple(sorted(matches, key=lambda d: (d.effective, d.id), reverse=True))


def search(docs: tuple[Document, ...], query: str):
    if not query.strip() or not docs:
        return docs
    passages = [" ".join([d.id, d.kind, *d.tags, d.title, d.body]) for d in docs]
    vectorizer = TfidfVectorizer(ngram_range=(1, 2), token_pattern=r"(?u)\b\w+\b")
    matrix = vectorizer.fit_transform(passages + [query])
    similarity = (matrix[:-1] @ matrix[-1].T).toarray().ravel()
    ranked = sorted(zip(docs, similarity), key=lambda pair: -pair[1])
    return tuple(doc for doc, score in ranked if score > 0)


def priority(docs):
    for doc in docs:
        body = doc.body.lower()
        if doc.kind.lower() == "operations memo" and "priority" in body and "order" in body:
            return doc


def deadline(docs):
    memo = priority(docs)
    if memo and re.search(r"within (seven|7) days", memo.body, re.I):
        return memo.effective + timedelta(days=7)


def initial_scope(data):
    candidates = sorted(data.history)
    target = next((k for k in candidates if priority(applicable(data, k))), None)
    if not target:
        flagged = (k for k in candidates if data.history[k].notes.str.contains("surge", case=False, na=False).any())
        target = next(flagged, candidates[0])
    linked = {r.key for r in data.receipts if r.notice and r.status in {"open", "confirmed", "unconfirmed"}}
    keys = [k for k in candidates if k[0] == target[0]]
    return tuple(sorted(keys, key=lambda k: k not in linked)[:2])


WORDS = "one two three four five six seven eight nine ten eleven twelve".split()
NUM = {word: n for n, word in enumerate(WORDS, 1)}


def terms(docs, pattern):
    """Read explicit numbers only from recognized policy phrases."""
    matches = []
    for doc in docs:
        for match in re.finditer(pattern, doc.body.lower()):
            values = match.groups()
            if all(v.isdecimal() or v in NUM for v in values):
                numbers = tuple(int(v) if v.isdecimal() else NUM[v] for v in values)
                matches.append((doc, numbers))
    return matches


def unique_term(matches):
    distinct = {numbers for _, numbers in matches}
    return distinct.pop() if len(distinct) == 1 else None
