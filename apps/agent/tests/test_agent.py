import json
import platform

import pytest
from autopilot_agent import cli


def test_check_succeeds_on_this_platform(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["system"] == platform.system()
    assert report["protocol_version"] == 1


def test_check_fails_on_an_unsupported_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli.platform, "system", lambda: "Darwin")
    assert cli.main(["check"]) == 1


def test_report_does_not_identify_the_computer() -> None:
    assert platform.node() not in json.dumps(cli.environment_report())
