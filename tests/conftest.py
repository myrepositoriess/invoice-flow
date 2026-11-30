import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from invoiceflow.app import build_app  # noqa: E402


@pytest.fixture
def app(tmp_path):
    return build_app(var=tmp_path / "var", extractor="heuristic", reset=True, notifier="file")


def inbox(name: str) -> dict:
    return json.loads((ROOT / "data" / "inbox" / name).read_text())


@pytest.fixture
def ingest(app):
    def _ingest(*names, run=True):
        results = [app.ingest(inbox(n)) for n in names]
        if run:
            app.run()
        return results
    return _ingest
