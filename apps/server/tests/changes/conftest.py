"""No test here reads the repo's own plugins."""

import pytest
from hostkit import catalog


@pytest.fixture(autouse=True)
def own_catalog(monkeypatch):
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
