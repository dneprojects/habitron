"""The translations match strings.json and are complete."""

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


@pytest.mark.parametrize("lang", ["en", "de"])
def test_translations_cover_strings(lang: str) -> None:
    """A key missing in a translation shows a fallback name in the UI."""
    source = _placeholders(COMPONENT / "strings.json")
    translated = _placeholders(COMPONENT / "translations" / f"{lang}.json")
    assert sorted(source.keys() ^ translated.keys()) == []


@pytest.mark.parametrize("lang", ["en", "de"])
def test_translations_have_no_references(lang: str) -> None:
    """Only core's build resolves [%key:...%]; a custom component shows it as is."""
    text = (COMPONENT / "translations" / f"{lang}.json").read_text(encoding="utf-8")
    assert "[%key:" not in text


def test_every_icon_has_a_translation_key() -> None:
    """icons.json is keyed by translation key; an unknown key gives no icon."""
    icons = json.loads((COMPONENT / "icons.json").read_text(encoding="utf-8"))
    strings = json.loads((COMPONENT / "strings.json").read_text(encoding="utf-8"))
    unknown = {
        platform: set(keys) - set(strings["entity"].get(platform, {}))
        for platform, keys in icons["entity"].items()
    }
    assert {platform: keys for platform, keys in unknown.items() if keys} == {}
