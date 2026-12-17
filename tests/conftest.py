import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def minirepo() -> str:
    return str(FIXTURES / "minirepo")


@pytest.fixture
def make_repo(tmp_path):
    """Create a temp repo from {relpath: text|bytes} and return its root str."""
    def _make(files: dict) -> str:
        for rel, content in files.items():
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                p.write_bytes(content)
            else:
                p.write_text(content)
        return str(tmp_path)
    return _make
