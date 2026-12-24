"""Each test starts with a fresh login limit. Tests of the limit itself still reach it."""
import sys

import pytest


@pytest.fixture(autouse=True)
def fresh_limits():
    for name in ("sre_agent.console", "sre_agent.viewer"):
        if name in sys.modules:
            for limit in sys.modules[name].app.state.limits:
                limit.hits.clear()
