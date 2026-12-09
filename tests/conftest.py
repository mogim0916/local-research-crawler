"""Shared test isolation for process-global state."""

import pytest

from local_crawler.providers import pubmed

# Captured at import time, before any test monkeypatches the module attributes.
_COOLDOWN_GATES = (pubmed._NCBI_GATE, pubmed._EPMC_GATE)


@pytest.fixture(autouse=True)
def _reset_provider_cooldowns():
    """Upstream-failure cooldowns are process-global; never let one test leak into another."""
    for gate in _COOLDOWN_GATES:
        gate.reset_cooldown()
    yield
    for gate in _COOLDOWN_GATES:
        gate.reset_cooldown()


@pytest.fixture(autouse=True)
def _isolate_openai_decisions_env(monkeypatch):
    """Never let a host-shell OPENAI_API_KEY or CRAWLER_DECISIONS_API leak into tests."""
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("CRAWLER_DECISIONS_API", raising=False)
