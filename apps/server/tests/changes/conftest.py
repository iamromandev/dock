"""No test here writes beside the real model cache or reads the repo's own plugins."""

import pytest
from hostkit import catalog, weights


@pytest.fixture(autouse=True)
def own_catalog_and_hub(tmp_path_factory, monkeypatch):
    monkeypatch.setattr(catalog, "builtin_dir", lambda: None)
    monkeypatch.setattr(weights, "HUB", tmp_path_factory.mktemp("hf") / "hub")  # an install records its pins beside it
