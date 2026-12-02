"""The translations use the placeholders strings.json defines."""

from collections.abc import Iterator
import json
from pathlib import Path
import re
from typing import Any

import pytest

COMPONENT = Path(__file__).parents[3] / "custom_components" / "habitron"


def _flat(tree: dict[str, Any], prefix: str = "") -> Iterator[tuple[str, str]]:
    for key, value in tree.items():
        if isinstance(value, dict):
            yield from _flat(value, f"{prefix}{key}.")
        else:
            yield f"{prefix}{key}", value


def _placeholders(path: Path) -> dict[str, set[str]]:
    tree = json.loads(path.read_text(encoding="utf-8"))
    return {
        key: set(re.findall(r"\{(\w+)\}", text))
        for key, text in _flat(tree)
        if isinstance(text, str)
    }


@pytest.mark.parametrize("lang", ["en", "de"])
def test_translation_placeholders_match_strings(lang: str) -> None:
    """A placeholder the code does not pass breaks the message in the UI."""
    source = _placeholders(COMPONENT / "strings.json")
    translated = _placeholders(COMPONENT / "translations" / f"{lang}.json")
    differing = {
        key: (source[key], translated[key])
        for key in source.keys() & translated.keys()
        if source[key] != translated[key]
    }
    assert differing == {}
