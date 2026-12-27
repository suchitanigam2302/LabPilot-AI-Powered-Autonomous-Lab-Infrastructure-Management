"""Joining a lab after a silent installation, and running as a Windows service."""

import json
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from autopilot_agent import cli, joining, service
from autopilot_agent.client import Refused, Unavailable
from autopilot_agent.joining import Setup, join, prepare, remove_data
from autopilot_agent.store import Identity

SERVER = "https://lab.example.com"


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    return folder


class Waits(threading.Event):
    """Records waits instead of waiting. Stops the agent when `then` runs out."""

    def __init__(self, *then: Callable[[], object]) -> None:
        super().__init__()
        self.then = list(then)
        self.seconds = 0.0

    def wait(self, timeout: float | None = None) -> bool:
        self.seconds += timeout or 0
        if self.then:
            self.then.pop(0)()
        else:
            self.set()
        return self.is_set()


def enrolls(folder: Path, *failures: Exception) -> tuple[Callable[[Setup], str], list[str]]:
    left, tokens = list(failures), []

    def enroll(setup: Setup) -> str:
        tokens.append(setup.token)
        if left:
            raise left.pop(0)
        Identity(server_url=setup.server, computer_id=setup.token, credential="c").save(folder)
        return "Enrolled."

    return enroll, tokens


def longest(_: float, limit: float) -> float:
    return limit


def nothing() -> None:
    pass


def test_it_joins_once_the_network_is_there_and_forgets_the_token(folder: Path) -> None:
    assert prepare(folder, SERVER, " ale_1 \n", replace=False)
    enroll, tokens = enrolls(folder, Unavailable("URLError"), Unavailable("URLError"))
    stop = Waits(*[nothing] * 100)
    saved = join(folder, stop, enroll, longest)
    assert saved and saved.computer_id == "ale_1"
    assert tokens == ["ale_1"] * 3
    assert stop.seconds == 15 + 30
    assert [file.name for file in folder.iterdir()] == ["identity.json"]


def test_a_wrong_token_is_deleted_and_a_new_one_works(folder: Path) -> None:
    prepare(folder, SERVER, "ale_old", replace=False)
    enroll, tokens = enrolls(folder, Refused(401, "invalid_enrollment_token", "No."))

    def new_token() -> None:
        assert not Setup.path(folder).exists()
        prepare(folder, SERVER, "ale_new", replace=False)

    assert join(folder, Waits(new_token), enroll)
    assert tokens == ["ale_old", "ale_new"]


def test_other_refusals_may_pass_and_are_retried_ever_more_slowly(folder: Path) -> None:
    prepare(folder, SERVER, "ale_1", replace=False)
    enroll, tokens = enrolls(folder, *[Refused(403, "monitoring_disabled", "Off.")] * 100)
    stop = Waits(*[nothing] * (24 * 3600 // joining.LOOK_SECONDS))
    assert join(folder, stop, enroll, longest) is None
    assert len(tokens) <= 32  # In one day.
    assert Setup.path(folder).exists()


def test_a_new_token_is_used_without_waiting(folder: Path) -> None:
    prepare(folder, SERVER, "ale_1", replace=False)
    enroll, tokens = enrolls(folder, *[Unavailable("x")] * 8)
    waits = [nothing] * 100
    waits[60] = lambda: prepare(folder, SERVER, "ale_2", replace=False) and None
    join(folder, Waits(*waits), enroll, longest)
    assert tokens.count("ale_1") == 5
    assert "ale_2" in tokens


def test_an_enrolled_computer_ignores_a_repeated_installation(folder: Path) -> None:
    Identity(server_url=SERVER, computer_id="old", credential="c").save(folder)
    assert not prepare(folder, SERVER, "ale_1", replace=False)
    assert not Setup.path(folder).exists()

    # Unless someone asks for it.
    assert prepare(folder, SERVER, "ale_1", replace=True)
    enroll, _ = enrolls(folder)
    saved = join(folder, Waits(), enroll)
    assert saved and saved.computer_id == "ale_1"


def test_a_token_that_was_already_used_does_not_stay_behind(folder: Path) -> None:
    """The computer lost power between joining and deleting the token."""
    prepare(folder, SERVER, "ale_1", replace=False)
    Identity(server_url=SERVER, computer_id="old", credential="c").save(folder)
    enroll, tokens = enrolls(folder)
    assert join(folder, Waits(), enroll)
    assert not tokens and not Setup.path(folder).exists()


def test_a_damaged_setup_file_does_not_stop_the_agent(folder: Path) -> None:
    Setup.path(folder).write_bytes(b"\xff{")
    assert join(folder, Waits(), enrolls(folder)[0]) is None
    assert not Setup.path(folder).exists()


@pytest.mark.parametrize("server", ["http://lab.example.com", "lab.example.com", ""])
def test_a_wrong_address_fails_at_once(folder: Path, server: str) -> None:
    with pytest.raises(SystemExit, match="https"):
        cli.main(["--data-dir", str(folder), "setup", "--server", server, "--token", "ale_1"])


def test_the_setup_command(folder: Path, capsys: pytest.CaptureFixture[str]) -> None:
    arguments = ["--data-dir", str(folder), "setup", "--server", SERVER, "--token"]
    assert cli.main([*arguments, "ale_secret"]) == 0
    assert json.loads(Setup.path(folder).read_text())["token"] == "ale_secret"  # noqa: S105
    assert "ale_secret" not in capsys.readouterr().out
    with pytest.raises(SystemExit, match="token"):
        cli.main([*arguments, " "])


def test_removing_the_data_leaves_other_files(folder: Path) -> None:
    prepare(folder, SERVER, "ale_1", replace=False)
    Identity(server_url=SERVER, computer_id="c", credential="s").save(folder)
    for name in ("buffer.sqlite3", "buffer.sqlite3-journal", "agent.log", "agent.log.1"):
        (folder / name).touch()
    (folder / "other.txt").touch()
    remove_data(folder)
    assert [file.name for file in folder.iterdir()] == ["other.txt"]
    (folder / "other.txt").unlink()
    remove_data(folder)
    assert not folder.exists()
    remove_data(folder)


@pytest.mark.parametrize("control", [service.CONTROL_STOP, service.CONTROL_PRESHUTDOWN])
def test_windows_can_stop_the_service(control: int) -> None:
    stop, states = threading.Event(), []
    assert service.on_control(control, stop, states.append) == 0
    assert stop.is_set() and states == [service.STOP_PENDING]


def test_other_controls_change_nothing() -> None:
    stop, states = threading.Event(), []
    assert service.on_control(service.CONTROL_INTERROGATE, stop, states.append) == 0
    assert service.on_control(99, stop, states.append) == service.NOT_IMPLEMENTED
    assert not stop.is_set() and not states


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_a_person_cannot_start_the_service_by_hand() -> None:
    with pytest.raises(SystemExit, match="Only Windows can start this"):
        service.serve(lambda _: None)
