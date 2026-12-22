from collections.abc import Iterator
from pathlib import Path

import no_network
import pytest

from steadyagent import Recorder

no_network.install()


@pytest.fixture(autouse=True)
def no_network_attempts() -> Iterator[None]:
    """Criterion 13: fail any test during which something reached for the network."""
    no_network.attempts.clear()
    yield
    assert no_network.attempts == []


@pytest.fixture
def recorder(tmp_path: Path) -> Recorder:
    return Recorder(tmp_path / ".steadyagent")
