import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(autouse=True)
def _bind_monitor_test_host():
    from harness import bind

    bind()
    yield
