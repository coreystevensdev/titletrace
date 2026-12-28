"""A setting that docker compose never passes on does nothing."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE = (ROOT / ".env.example").read_text()
COMPOSE = (ROOT / "docker-compose.yml").read_text()


def test_compose_passes_on_every_setting_in_the_template():
    names = re.findall(r"^([A-Z][A-Z0-9_]*)=", TEMPLATE, re.M)

    assert "ATTOM_API_KEY" in names
    assert [name for name in names if f"- {name}=" not in COMPOSE] == []


def test_compose_passes_on_every_setting_the_code_reads():
    code = "".join(path.read_text() for path in (ROOT / "src").rglob("*.py"))
    names = set(re.findall(r'environ(?:\.get\(|\[)"([A-Z_]+)"', code))

    assert "TITLETRACE_TRACES_PER_HOUR" in names
    assert sorted(name for name in names if f"- {name}=" not in COMPOSE) == []


def test_the_spending_ledgers_outlive_the_container():
    """They sat in its /tmp, so building it again handed out a new budget."""
    assert re.findall(r"_LEDGER=(.+)/\w+\.json$", COMPOSE, re.M) == ["/state", "/state"]
    assert "- state:/state\n" in COMPOSE


def test_a_blank_setting_in_the_template_really_is_blank():
    """Compose reads a comment after a blank value as the value, so tracing would
    be set to a sentence."""
    assert not re.findall(r"^[A-Z][A-Z0-9_]*=[ \t]*#.*", TEMPLATE, re.M)
