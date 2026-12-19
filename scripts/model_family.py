"""Which model family (roles.json provider) a model name belongs to; used by safe-merge."""

from __future__ import annotations

import re
from typing import Callable

ALIASES = {"claude": "claude", "anthropic": "claude", "sonnet": "claude", "haiku": "claude", "opus": "claude",
           "openai": "codex", "codex": "codex", "gpt": "codex", "google": "antigravity", "gemini": "antigravity",
           "antigravity": "antigravity"}


def resolver(roles: dict) -> Callable[[str], set[str]]:
    """A function from a model name to its families: provider names it contains, label words only one provider
    uses in roles.json, and the well-known aliases. An empty set means the name is unknown."""
    owners: dict[str, set[str]] = {}

    def walk(node: object) -> None:
        if isinstance(node, dict):
            provider, label = node.get("provider"), node.get("model_label")
            if isinstance(provider, str) and isinstance(label, str):
                for word in re.findall(r"[a-z]{3,}", label.lower()):
                    owners.setdefault(word, set()).add(provider)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(roles.get("roles", {}))
    providers = {provider for found in owners.values() for provider in found}
    words = {word: next(iter(found)) for word, found in owners.items() if len(found) == 1}

    def families(text: str) -> set[str]:
        lowered = text.lower()
        result = {provider for provider in providers if provider in lowered}
        result.update(words[word] for word in re.findall(r"[a-z]{3,}", lowered) if word in words)
        result.update(owner for word, owner in ALIASES.items() if re.search(rf"\b{word}\b", lowered))
        return result

    return families
