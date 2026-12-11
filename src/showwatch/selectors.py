"""Loader for the central selector registry (selectors.yaml)."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

_DEFAULT = Path(__file__).with_name("selectors.yaml")


class Selectors:
    def __init__(self, data: dict[str, Any]):
        if not isinstance(data, dict) or not data:
            raise ValueError("selectors.yaml must contain a non-empty YAML mapping")
        self._data = data

    def raw(self, dotted: str) -> Any:
        node: Any = self._data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                raise KeyError(f"selector '{dotted}' not defined in selectors.yaml")
            node = node[part]
        return node

    def get(self, dotted: str, **fmt: Any) -> list[str]:
        """Return ordered fallback list for `group.key`, with {placeholders} filled."""
        node = self.raw(dotted)
        if isinstance(node, str):
            items: list[Any] = [node]
        elif isinstance(node, list) and len(node) > 0:
            items = node
        else:
            raise ValueError(f"selector '{dotted}' must be a non-empty string or non-empty list of strings")

        out: list[str] = []
        for item in items:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"selector '{dotted}' contains an invalid or empty entry: {item!r}")
            out.append(item.format(**fmt) if fmt else item)
        return out

    def first(self, dotted: str, **fmt: Any) -> str:
        return self.get(dotted, **fmt)[0]

    def url(self, key: str, **fmt: Any) -> str:
        return self.first(f"urls.{key}", **fmt)


@lru_cache(maxsize=4)
def load_selectors(path: str | Path | None = None) -> Selectors:
    p = Path(path) if path else _DEFAULT
    try:
        with p.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as e:
        raise ValueError(f"Malformed YAML in {p}: {e}") from e
    return Selectors(data)
