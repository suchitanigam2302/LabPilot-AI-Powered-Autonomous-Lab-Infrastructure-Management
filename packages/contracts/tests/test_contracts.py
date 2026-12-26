from autopilot_contracts import PROTOCOL_VERSION


def test_protocol_version() -> None:
    assert PROTOCOL_VERSION == 1
