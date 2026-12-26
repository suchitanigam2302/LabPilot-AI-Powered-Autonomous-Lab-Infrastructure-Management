import argparse
from datetime import UTC, datetime

import pytest
from autopilot_contracts import Sample
from autopilot_simulator import SCENARIOS, local_server, sample


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_invented_samples_follow_the_contract(scenario: str) -> None:
    Sample.model_validate(sample(scenario, datetime(2026, 12, 26, 9, tzinfo=UTC)))


def test_simulated_computers_stay_on_this_machine() -> None:
    assert local_server("http://localhost:8000")
    with pytest.raises(argparse.ArgumentTypeError):
        local_server("https://lab.example.com")
