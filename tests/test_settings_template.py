"""A setting in .env.example that docker compose never passes on does nothing."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / ".env.example").read_text()


def test_compose_passes_on_every_setting_in_the_template():
    compose = (ROOT / "docker-compose.yml").read_text()
    names = re.findall(r"^([A-Z][A-Z0-9_]*)=", TEMPLATE, re.M)

    assert "ATTOM_API_KEY" in names
    assert [name for name in names if f"- {name}=" not in compose] == []


def test_a_blank_setting_in_the_template_really_is_blank():
    """Compose reads a comment after a blank value as the value, so tracing would
    be set to a sentence."""
    assert not re.findall(r"^[A-Z][A-Z0-9_]*=[ \t]*#.*", TEMPLATE, re.M)
