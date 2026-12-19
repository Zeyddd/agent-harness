"""Read the selected-skill metadata without loading package bodies for search."""

from __future__ import annotations

import math
import re
from pathlib import Path

from transactions import load_json


def tokens(value: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", value.casefold()))


SELECTION_GROUPS = ("task_selected", "intent_selected_modes", "manual_only")


def catalog_index(root: Path) -> dict[str, dict]:
    source = load_json(root / "catalogue" / "selected-skills.json")
    if not source:
        raise ValueError(f"No skill selection in {root}")
    entries = [entry for group in SELECTION_GROUPS for entry in source[group]]
    indexed = {entry["name"]: entry for entry in entries}
    if len(entries) != len(indexed):
        raise ValueError("Duplicate canonical entry in catalogue")
    return indexed


STOPWORDS = frozenset(
    "a an and are as at be by can do for from how i in into is it its me my of on or our so that the "
    "this to use using want we what when where which with you your need needs help please".split()
)
SUFFIXES = ("ations", "ation", "nesses", "ness", "ments", "ment", "ings", "ing", "ies", "ers", "er", "es", "ed", "s")
# A match in the name or the provider-facing description says more than one in the body.
META_WEIGHTS = {"name": 4.0, "summary": 3.0, "vocabulary": 3.0, "examples": 2.0, "category": 1.0}
BODY_WEIGHT = 0.5
CATEGORY_TERMS = {
    "Frontend and UX": "ui user interface frontend web page screen",
    "Data": "database databases db sql datastore",
    "Security": "secure vulnerability vulnerabilities audit",
    "Testing and review": "test tests testing qa review",
    "Delivery and operations": "devops deploy deployment ops infrastructure",
    "Backend and APIs": "backend server service api",
    "Machine learning": "ml model training",
}
BROWSING = frozenset("find list show all every which what any available".split())
PREFIX_MIN = 4


def stem(word: str) -> str:
    for suffix in SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)] + ("i" if suffix == "ies" else "")
            break
    if word.endswith("y") and len(word) > 3:
        word = word[:-1] + "i"
    if len(word) > 4 and word[-1] == word[-2] and word[-1] not in "lsz":
        word = word[:-1]
    return word


def terms(value: str) -> list[str]:
    return [stem(word) for word in re.findall(r"[^\W_]+", value.casefold()) if word not in STOPWORDS]


def query_terms_for(query: str) -> set[str]:
    """Drop the browsing words of "find all ui skills" so the topic words decide the ranking."""
    words = re.findall(r"[^\W_]+", query.casefold())
    if {"skill", "skills"} & set(words):
        words = [word for word in words if word not in BROWSING and word not in {"skill", "skills"}]
    return {stem(word) for word in words if word not in STOPWORDS} or set(terms(query))


def _description(text: str) -> str:
    header, _, _ = text.partition("\n---")
    match = re.search(r"^description:\s*(.*(?:\n[ \t]+.*)*)", header, re.M)
    return match.group(1) if match else ""


def _document(root: Path | None, name: str, entry: dict) -> tuple[dict[str, float], dict[str, float]]:
    body = description = ""
    if root is not None:
        try:
            text = (root / "skills" / name / "SKILL.md").read_text(encoding="utf-8")
            description, body = _description(text), text
        except OSError:
            pass
    fields = {
        "name": name.replace("-", " "),
        "summary": " ".join((entry["purpose"], description)),
        "vocabulary": " ".join((*entry.get("aliases", []), *entry.get("task_vocabulary", []))),
        "examples": " ".join(entry.get("examples", [])),
        "category": f"{entry['category']} {CATEGORY_TERMS.get(entry['category'], '')}",
    }
    meta: dict[str, float] = {}
    for field, text in fields.items():
        for word in terms(text):
            meta[word] = meta.get(word, 0.0) + META_WEIGHTS[field]
    content: dict[str, float] = {}
    for word in terms(body):
        content[word] = content.get(word, 0.0) + 1.0
    return meta, content


def _matches(counts: dict[str, float], term: str) -> float:
    """Count a query term, letting it also match longer words that start with it (debug -> debugger)."""
    if len(term) < PREFIX_MIN:
        return counts.get(term, 0.0)
    return sum(value for word, value in counts.items() if word.startswith(term))


def _bm25(documents: dict[str, dict[str, float]], query_terms: set[str]) -> dict[str, float]:
    lengths = {name: sum(counts.values()) for name, counts in documents.items()}
    average = (sum(lengths.values()) / len(lengths)) or 1.0
    total = len(documents)
    scores = dict.fromkeys(documents, 0.0)
    for term in query_terms:
        counts = {name: _matches(document, term) for name, document in documents.items()}
        frequency = sum(1 for value in counts.values() if value)
        if not frequency:
            continue
        idf = math.log(1 + (total - frequency + 0.5) / (frequency + 0.5))
        for name, count in counts.items():
            if count:
                scores[name] += idf * count * 2.2 / (count + 1.2 * (0.25 + 0.75 * lengths[name] / average))
    return scores


def search(entries: dict, query: str, limit: int = 5, root: Path | None = None) -> list[dict]:
    """Rank skills by field-weighted BM25 over their metadata plus a smaller full-text contribution."""
    exact = query.strip().casefold()
    query_terms = query_terms_for(query)
    if not query_terms and not exact:
        return []
    candidates = entries
    documents = {name: _document(root, name, entry) for name, entry in candidates.items()}
    meta = _bm25({name: pair[0] for name, pair in documents.items()}, query_terms)
    body = _bm25({name: pair[1] for name, pair in documents.items()}, query_terms)
    results = []
    for name, entry in candidates.items():
        alias = exact in {item.casefold() for item in entry.get("aliases", [])}
        score = meta[name] + BODY_WEIGHT * body[name]
        if name.casefold() == exact or alias or score > 0:
            results.append((name.casefold() != exact, not alias, -score, name, entry))
    return [item[-1] for item in sorted(results)[:limit]]


def brief(entry: dict) -> dict:
    return {"name": entry["name"], "category": entry["category"], "purpose": entry["purpose"],
            "routing_policy": entry["routing_policy"]}


def categories(entries: dict) -> dict[str, int]:
    counts: dict[str, int] = {}
    for entry in entries.values():
        counts[entry["category"]] = counts.get(entry["category"], 0) + 1
    return dict(sorted(counts.items()))


def listing(entries: dict, category: str | None = None) -> list[dict]:
    """Every catalogue entry, whatever its routing policy, optionally limited to one category."""
    wanted = category.strip().casefold() if category else None
    known = {name.casefold() for name in categories(entries)}
    if wanted is not None and wanted not in known:
        raise ValueError(f"Unknown category {category!r}; choose from: {', '.join(categories(entries))}")
    return [brief(entry) for _, entry in sorted(entries.items())
            if wanted is None or entry["category"].casefold() == wanted]


def describe(entry: dict) -> dict:
    information = {key: entry[key] for key in (
        "name", "purpose", "category", "routing_policy", "rationale",
        "routine_advertisement", "declared_prerequisites",
    )}
    return information


def select(entries: dict, lookup: str) -> dict:
    query = lookup.strip().casefold()
    if query in entries:
        return entries[query]
    for entry in entries.values():
        if query in {alias.casefold() for alias in entry.get("aliases", [])}:
            return entry
    raise ValueError(f"Unknown skill ID: {lookup}")


def show(root: Path, entry: dict) -> dict:
    package = (root / "skills" / entry["name"]).resolve()
    return describe(entry) | {
        "package_base": str(package),
        "body": (package / "SKILL.md").read_text(encoding="utf-8"),
    }
