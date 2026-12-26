"""The executor decides alone whether a command may run. These tests block a release."""

import ast
import base64
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import autopilot_executor
import jwt
import pytest
from autopilot_action_catalog import CATALOG
from autopilot_contracts import ENVELOPE_TYPE, CommandEvent, ExecutorStatus
from autopilot_executor import cli, handlers, programs, temp_files
from autopilot_executor.config import Config, key_id
from autopilot_executor.handlers import HANDLERS, Outcome
from autopilot_executor.journal import Journal
from autopilot_executor.service import Executor
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

NOW = 1_800_000_000.0
DAY = 86400


class Computer:
    """One computer with an executor whose actions only write down that they ran."""

    def __init__(self, folder: Path) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.public = self.key.public_key().public_bytes_raw()
        self.state = folder / "state"
        self.exchange = folder / "exchange"
        self.state.mkdir()
        for name in ("inbox", "outbox"):
            (self.exchange / name).mkdir(parents=True)
        self.config = Config(
            org_id=uuid4(),
            computer_id=uuid4(),
            dispatcher_keys=[base64.b64encode(self.public).decode()],
            allowed_actions=["sync_time", "clear_temp_files", "restart_service"],
        )
        self.ran: list[tuple[str, dict[str, Any]]] = []
        self.now = NOW
        self.boot = "boot-1"
        self.outcome: Callable[[], Outcome] = Outcome
        self.start()

    def start(self) -> None:
        """Start the program, or start it again after a stop."""

        def pretend(key: str) -> handlers.Handler:
            def run(params: Mapping[str, Any]) -> Outcome:
                self.ran.append((key, dict(params)))
                return self.outcome()

            return run

        self.journal = Journal(self.state)
        self.executor = Executor(
            self.config,
            self.journal,
            self.exchange,
            {key: pretend(key) for key in CATALOG},
            clock=lambda: self.now,
            boot_marker=lambda: self.boot,
        )

    def claims(self, **changes: Any) -> dict[str, Any]:
        return {
            "iss": "autopilot-dispatcher",
            "aud": "autopilot-executor",
            "command_id": str(uuid4()),
            "action_request_id": str(uuid4()),
            "org_id": str(self.config.org_id),
            "computer_id": str(self.config.computer_id),
            "action_key": "sync_time",
            "action_version": 1,
            "params": {},
            "iat": int(self.now),
            "exp": int(self.now) + 300,
        } | changes

    def sign(self, claims: dict[str, Any], **header: Any) -> str:
        headers = {"typ": ENVELOPE_TYPE, "kid": key_id(self.public)} | header
        return jwt.encode(claims, self.key, algorithm="EdDSA", headers=headers)

    def put(self, command_id: str, token: str) -> None:
        (self.exchange / "inbox" / f"{command_id}.command").write_text(token, encoding="utf-8")

    def event(self, command_id: str) -> tuple[str, str]:
        text = (self.exchange / "outbox" / f"{command_id}.json").read_text(encoding="utf-8")
        event = CommandEvent.model_validate_json(text)
        return event.status, event.result.code

    def deliver(self, token: str, command_id: str) -> tuple[str, str]:
        self.put(command_id, token)
        self.executor.step()
        assert list((self.exchange / "inbox").iterdir()) == []
        return self.event(command_id)

    def send(self, **changes: Any) -> tuple[str, str]:
        claims = self.claims(**changes)
        return self.deliver(self.sign(claims), claims["command_id"])


@pytest.fixture
def pc(tmp_path: Path) -> Computer:
    return Computer(tmp_path)


def test_a_signed_command_runs_once(pc: Computer) -> None:
    assert pc.send(action_key="clear_temp_files", params={"min_age_days": 30}) == (
        "succeeded",
        "ok",
    )
    assert pc.ran == [("clear_temp_files", {"min_age_days": 30})]


def b64(value: Any) -> str:
    return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")


def forgeries(pc: Computer) -> dict[str, tuple[str, str]]:
    claims = pc.claims()
    good = pc.sign(claims)
    header, payload, signature = good.split(".")
    stranger = Ed25519PrivateKey.generate()
    head = {"typ": ENVELOPE_TYPE, "kid": key_id(pc.public)}
    own_kid = head | {"kid": key_id(stranger.public_key().public_bytes_raw())}
    changed = b64(claims | {"action_key": "restart_service"})
    tokens = {
        "another key": jwt.encode(claims, stranger, algorithm="EdDSA", headers=head),
        "another key and its own id": jwt.encode(
            claims, stranger, algorithm="EdDSA", headers=own_kid
        ),
        "no algorithm": f"{b64(head | {'alg': 'none'})}.{payload}.",
        "public key as shared secret": jwt.encode(
            claims, pc.public, algorithm="HS256", headers=head
        ),
        "changed content": f"{header}.{changed}.{signature}",
        "no signature": f"{header}.{payload}.",
        "a session token": pc.sign(claims, typ="JWT"),
        "a key inside the token": pc.sign(claims, kid="other", jwk={"kty": "OKP"}),
        "another issuer": pc.sign(claims | {"iss": "autopilot-api"}),
        "another audience": pc.sign(claims | {"aud": "autopilot-ai-api"}),
        "an extra field": pc.sign(claims | {"command": "whoami"}),
        "a missing field": pc.sign({k: v for k, v in claims.items() if k != "computer_id"}),
        "nonsense": "a.b.c",
        "empty": "",
        "a shell command": "shutdown /r",
        "too long": good + "x" * 9000,
    }
    return {name: (token, claims["command_id"]) for name, token in tokens.items()}


def test_forged_commands_never_run(pc: Computer) -> None:
    for name, (token, command_id) in forgeries(pc).items():
        assert pc.deliver(token, command_id) == ("rejected", "bad_signature"), name
    assert pc.ran == []


def test_a_forgery_does_not_block_the_real_command(pc: Computer) -> None:
    claims = pc.claims()
    pc.deliver("a.b.c", claims["command_id"])
    assert pc.deliver(pc.sign(claims), claims["command_id"]) == ("succeeded", "ok")


def test_a_valid_command_under_another_name_is_refused(pc: Computer) -> None:
    claims = pc.claims()
    assert pc.deliver(pc.sign(claims), str(uuid4())) == ("rejected", "bad_signature")
    assert pc.ran == []


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"computer_id": str(uuid4())}, "wrong_computer"),
        ({"org_id": str(uuid4())}, "wrong_computer"),
        ({"iat": NOW - 400, "exp": NOW - 100}, "expired"),
        ({"iat": NOW - 300, "exp": NOW}, "expired"),
        ({"exp": NOW + 301}, "expired"),  # Lives longer than allowed.
        ({"exp": NOW - 1, "iat": NOW}, "expired"),
        ({"iat": NOW + 61, "exp": NOW + 361}, "clock_wrong"),
        ({"action_key": "run_command"}, "unknown_action"),
        ({"action_version": 2}, "unknown_action"),
        ({"action_key": "flush_dns_cache"}, "blocked_by_policy"),
        ({"action_key": "restart_computer", "params": {"delay_seconds": 60}}, "blocked_by_policy"),
        ({"params": {"command": "whoami"}}, "invalid_params"),
        ({"action_key": "clear_temp_files", "params": {"min_age_days": 1}}, "invalid_params"),
        ({"action_key": "clear_temp_files", "params": {"min_age_days": "30"}}, "invalid_params"),
        ({"action_key": "restart_service", "params": {"service_key": "sshd"}}, "invalid_params"),
    ],
)
def test_a_genuine_command_must_also_be_allowed(
    pc: Computer, changes: dict[str, Any], code: str
) -> None:
    whole = {k: int(v) if isinstance(v, float) else v for k, v in changes.items()}
    claims = pc.claims(**whole)
    token = pc.sign(claims)
    assert pc.deliver(token, claims["command_id"]) == ("rejected", code)
    # Refused once means refused for good, even if the clock changes.
    pc.now = NOW - 200
    assert pc.deliver(token, claims["command_id"])[0] == "rejected"
    assert pc.ran == []


def test_a_repeated_command_reports_the_first_result(pc: Computer) -> None:
    pc.outcome = lambda: Outcome("failed", {})
    claims = pc.claims()
    token = pc.sign(claims)
    assert pc.deliver(token, claims["command_id"]) == ("failed", "failed")
    pc.outcome = Outcome
    for restart in (False, True):
        if restart:
            pc.journal.close()
            pc.start()
        assert pc.deliver(token, claims["command_id"]) == ("failed", "failed")
    assert len(pc.ran) == 1


def test_a_crash_in_the_middle_never_runs_the_command_again(pc: Computer) -> None:
    class Crash(BaseException):
        pass

    def crash() -> Outcome:
        raise Crash

    pc.outcome = crash
    claims = pc.claims()
    token = pc.sign(claims)
    pc.put(claims["command_id"], token)
    with pytest.raises(Crash):
        pc.executor.step()
    pc.journal.close()
    pc.outcome = Outcome
    pc.start()
    assert pc.event(claims["command_id"]) == ("unknown", "executor_restarted")
    assert pc.deliver(token, claims["command_id"]) == ("unknown", "executor_restarted")
    assert len(pc.ran) == 1


def test_a_damaged_journal_stops_the_executor(pc: Computer) -> None:
    # Starting with an empty one would forget which commands already ran.
    pc.journal.close()
    (pc.state / "journal.sqlite3").write_bytes(b"damaged" * 1000)
    with pytest.raises(Exception, match="not a database"):
        pc.start()


def test_the_journal_outlives_every_envelope(pc: Computer) -> None:
    claims = pc.claims()
    pc.deliver(pc.sign(claims), claims["command_id"])
    pc.journal.prune()
    assert pc.journal.get(claims["command_id"])


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (subprocess.TimeoutExpired("x", 1), "timed_out"),
        (OSError("C:\\Users\\rahul"), "failed"),
    ],
)
def test_failures_become_codes(pc: Computer, error: Exception, code: str) -> None:
    def fail() -> Outcome:
        raise error

    pc.outcome = fail
    claims = pc.claims()
    assert pc.deliver(pc.sign(claims), claims["command_id"]) == ("failed", code)
    outbox = pc.exchange / "outbox"
    assert "rahul" not in "".join(p.read_text("utf-8") for p in outbox.iterdir())


def test_a_restart_counts_only_after_the_computer_started_again(pc: Computer) -> None:
    pc.config = pc.config.model_copy(update={"allowed_actions": ["restart_computer"]})
    pc.start()

    def restart() -> str:
        claims = pc.claims(action_key="restart_computer", params={"delay_seconds": 60})
        assert pc.deliver(pc.sign(claims), claims["command_id"]) == ("accepted", "ok")
        return str(claims["command_id"])

    first = restart()
    pc.journal.close()
    pc.start()  # Only the program restarted, not the computer.
    pc.executor.step()
    assert pc.event(first) == ("accepted", "ok")
    pc.boot = "boot-2"
    pc.executor.step()
    assert pc.event(first) == ("succeeded", "ok")
    second = restart()
    pc.now += 60 + 901
    pc.executor.step()
    assert pc.event(second) == ("failed", "restart_not_confirmed")


def test_the_executor_announces_what_it_accepts(pc: Computer) -> None:
    pc.executor.step()
    text = (pc.exchange / "outbox" / "status.json").read_text(encoding="utf-8")
    status = ExecutorStatus.model_validate_json(text)
    assert status.actions == {"sync_time": 1, "clear_temp_files": 1, "restart_service": 1}


@pytest.mark.skipif(sys.platform == "win32", reason="Linux only")
def test_links_in_the_inbox_are_not_followed(pc: Computer, tmp_path: Path) -> None:
    claims = pc.claims()
    outside = tmp_path / "outside"
    outside.write_text(pc.sign(claims))
    (pc.exchange / "inbox" / f"{claims['command_id']}.command").symlink_to(outside)
    pc.executor.step()
    assert outside.exists()
    assert pc.ran == []


# --- Setup ---


def test_setup_pins_the_identity_and_leaves_high_risk_off(pc: Computer, tmp_path: Path) -> None:
    agent = tmp_path / "agent"
    agent.mkdir()
    ids = {"org_id": str(uuid4()), "computer_id": str(uuid4())}
    (agent / "identity.json").write_text(json.dumps(ids | {"credential": "ald_x"}))
    key = base64.b64encode(pc.public).decode()
    state = tmp_path / "new-state"
    assert "restart_computer" not in cli.setup(state, agent, [key], [])
    config = Config.load(state)
    assert (str(config.org_id), str(config.computer_id)) == (ids["org_id"], ids["computer_id"])
    assert "restart_computer" not in config.allowed_actions
    assert "ald_x" not in Config.path(state).read_text()
    assert "restart_computer" in cli.setup(state, agent, [key], ["restart_computer"])
    with pytest.raises(ValueError, match="32 bytes"):
        cli.setup(state, agent, [base64.b64encode(b"short").decode()], [])
    (agent / "identity.json").write_text(json.dumps({"computer_id": ids["computer_id"]}))
    with pytest.raises(SystemExit, match="Enroll"):
        cli.setup(state, agent, [key], [])


@pytest.mark.skipif(sys.platform == "win32", reason="Linux only")
@pytest.mark.parametrize("item", ["state", "config"])
def test_settings_that_others_can_change_are_refused(pc: Computer, item: str) -> None:
    path = Config.path(pc.state)
    path.write_text(pc.config.model_dump_json())
    path.chmod(0o600)
    pc.state.chmod(0o700)
    assert Config.load(pc.state) == pc.config
    (pc.state if item == "state" else path).chmod(0o777)
    with pytest.raises(PermissionError):
        Config.load(pc.state)


def test_the_executor_needs_administrator_rights(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "is_administrator", lambda: False)
    with pytest.raises(SystemExit, match="administrator"):
        cli.main(["run"])


# --- What the actions do ---

SOURCE = Path(autopilot_executor.__file__).parent


def test_only_one_module_starts_programs_and_never_through_a_shell() -> None:
    for path in SOURCE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword):
                assert node.arg != "shell", path.name
            if not isinstance(node, ast.Call):
                continue
            called = ast.unparse(node.func)
            if called.startswith("subprocess."):
                assert (path.name, called) == ("programs.py", "subprocess.run")
            banned = ("os.system", "os.popen", "os.exec", "os.spawn", "os.startfile")
            assert not called.startswith(banned), (path.name, called)
            assert called not in ("eval", "exec", "compile", "__import__"), (path.name, called)


def test_the_executor_never_uses_the_network() -> None:
    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                root = name.split(".")[0]
                assert root not in {"socket", "urllib", "http", "httpx", "asyncio", "ssl"}, path


def test_every_action_has_code_and_every_code_an_action() -> None:
    assert set(HANDLERS) == set(CATALOG)


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []

    def record(program: str, arguments: list[str], timeout: int = 60) -> int:
        calls.append((program, list(arguments)))
        return 0

    monkeypatch.setattr(programs, "start", record)
    return calls


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_exact_programs_on_windows(started: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:
    class Service:
        states = iter(["running", "stopped", "running"])

        def status(self) -> str:
            return next(self.states)

    monkeypatch.setattr(handlers.psutil, "win_service_get", lambda _: Service())
    assert HANDLERS["flush_dns_cache"]({}).code == "ok"
    assert HANDLERS["sync_time"]({}).code == "ok"
    assert HANDLERS["restart_service"]({"service_key": "print_spooler"}).code == "ok"
    assert HANDLERS["restart_computer"]({"delay_seconds": 90}).code == "ok"
    assert started == [
        ("ipconfig", ["/flushdns"]),
        ("w32tm", ["/resync"]),
        ("sc", ["stop", "Spooler"]),
        ("sc", ["start", "Spooler"]),
        ("shutdown", ["/r", "/t", "90", "/d", "p:0:0", "/c", handlers.RESTART_NOTICE]),
    ]


@pytest.mark.skipif(sys.platform == "win32", reason="Linux only")
def test_exact_programs_on_linux(
    started: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(handlers, "UNIT_FOLDERS", (str(tmp_path),))
    assert HANDLERS["restart_service"]({"service_key": "print_spooler"}).code == (
        "service_not_installed"
    )
    assert HANDLERS["sync_time"]({}).code == "service_not_installed"
    resolver = tmp_path / "resolvectl"
    monkeypatch.setitem(programs._LINUX, "resolvectl", str(resolver))
    assert HANDLERS["flush_dns_cache"]({}).code == "not_supported"
    resolver.touch()
    (tmp_path / "cups.service").touch()
    (tmp_path / "systemd-timesyncd.service").touch()
    HANDLERS["flush_dns_cache"]({})
    HANDLERS["restart_service"]({"service_key": "print_spooler"})
    HANDLERS["sync_time"]({})
    HANDLERS["restart_computer"]({"delay_seconds": 90})
    assert started == [
        ("resolvectl", ["flush-caches"]),
        ("systemctl", ["restart", "cups.service"]),
        ("systemctl", ["restart", "systemd-timesyncd.service"]),
        ("shutdown", ["-r", "+2", handlers.RESTART_NOTICE]),
    ]


def test_programs_are_fixed_files(monkeypatch: pytest.MonkeyPatch) -> None:
    # Changing the environment must not change what runs.
    monkeypatch.setenv("PATH", "/evil")
    monkeypatch.setenv("SystemRoot", "C:\\evil")
    path = Path(programs.locate("shutdown"))
    assert path.is_absolute()
    assert "evil" not in str(path)
    with pytest.raises((KeyError, FileNotFoundError)):
        programs.locate("cmd")  # type: ignore[arg-type]


def test_a_failing_program_is_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(programs, "locate", lambda _: sys.executable)
    monkeypatch.setattr(programs, "start", lambda *_, **__: 5)
    assert HANDLERS["flush_dns_cache"]({}).code == "failed"


def test_refresh_inventory_changes_nothing(started: list[Any]) -> None:
    outcome = HANDLERS["refresh_inventory"]({})
    assert set(outcome.metrics) == CATALOG["refresh_inventory"].result_metrics
    assert started == []


def test_the_boot_marker_is_stable() -> None:
    assert handlers.boot_marker()
    assert handlers.boot_marker() == handlers.boot_marker()


# --- Deleting old files ---


def make(path: Path, days: float, size: int = 10) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    age(path, days)
    return path


def age(path: Path, days: float) -> None:
    then = time.time() - days * DAY
    os.utime(path, (then, then))
    if sys.platform == "win32":
        # Windows also counts the creation date, which os.utime leaves alone.
        import ctypes

        ticks = int((then + 11_644_473_600) * 10_000_000)
        stamp = (ctypes.c_uint32 * 2)(ticks & 0xFFFFFFFF, ticks >> 32)
        kernel = ctypes.WinDLL("kernel32")
        kernel.CreateFileW.restype = ctypes.c_void_p
        handle = ctypes.c_void_p(kernel.CreateFileW(str(path), 0x100, 7, None, 3, 0x02000000, None))
        assert kernel.SetFileTime(handle, ctypes.byref(stamp), None, None)
        kernel.CloseHandle(handle)


# Linux updates the change time on every edit, so tests cannot make a file look old there.
# Moving the clock forward has the same effect.
@pytest.fixture
def later(monkeypatch: pytest.MonkeyPatch) -> Callable[[float], None]:
    def move(days: float) -> None:
        real = time.time
        monkeypatch.setattr(temp_files.time, "time", lambda: real() + days * DAY)

    return move


def test_only_old_files_are_deleted(tmp_path: Path, later: Callable[[float], None]) -> None:
    root = tmp_path / "Temp"
    old = make(root / "sub" / "old.tmp", 40, size=100)
    if sys.platform == "win32":
        new = make(root / "new.tmp", 5)
        opened_lately = make(root / "read.tmp", 40)
        os.utime(opened_lately, (time.time(), time.time() - 40 * DAY))
        kept = {new, opened_lately}
    else:
        later(31)
        kept = set()
    tally = temp_files.clear([root, tmp_path / "missing"], 30)
    assert (tally.files_deleted, tally.bytes_freed) == (1, 100)
    assert not old.exists()
    assert all(path.exists() for path in kept)
    assert (root / "sub").is_dir()  # Folders stay, because a program may expect them.


def test_nothing_new_is_deleted(tmp_path: Path) -> None:
    fresh = make(tmp_path / "Temp" / "fresh.tmp", 0)
    assert temp_files.clear([tmp_path / "Temp"], 7).files_deleted == 0
    assert fresh.exists()


def link_folder(link: Path, target: Path) -> None:
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def test_links_never_lead_outside(tmp_path: Path, later: Callable[[float], None]) -> None:
    """A student plants a link in the shared folder that points at important files."""
    root = tmp_path / "Temp"
    root.mkdir()
    precious = make(tmp_path / "Homework" / "essay.docx", 100)
    link_folder(root / "innocent", precious.parent)
    later(0 if sys.platform == "win32" else 100)
    assert temp_files.clear([root], 7).files_deleted == 0
    assert precious.exists()
    # The shared folder itself replaced by a link.
    link_folder(tmp_path / "Swapped", precious.parent)
    if sys.platform == "win32":
        assert temp_files.clear([tmp_path / "Swapped"], 7).files_deleted == 0
    else:
        with pytest.raises(OSError, match=r"directory|symbolic"):
            temp_files.clear([tmp_path / "Swapped"], 7)
    assert precious.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_a_folder_swapped_for_a_link_while_working_is_noticed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "Temp"
    make(root / "sub" / "essay.docx", 100)
    precious = make(tmp_path / "Homework" / "essay.docx", 100)
    real = os.scandir

    def swap(path: str) -> Any:
        entries = list(real(path))
        if path.endswith("sub"):
            # Between listing the folder and opening the file.
            (root / "sub").rename(tmp_path / "moved")
            link_folder(root / "sub", precious.parent)
        return entries

    monkeypatch.setattr(temp_files.os, "scandir", swap)
    tally = temp_files.clear([root], 7)
    assert (tally.files_deleted, tally.files_skipped) == (0, 1)
    assert precious.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="Linux only")
def test_only_regular_files_are_touched_on_linux(
    tmp_path: Path, later: Callable[[float], None]
) -> None:
    root = tmp_path / "Temp"
    private = make(root / "systemd-private-abc" / "tmp" / "x", 0)
    os.mkfifo(root / "pipe")
    (root / "link").symlink_to("/etc/passwd")
    later(100)
    assert temp_files.clear([root], 7).files_deleted == 0
    assert private.exists()
    assert (root / "pipe").exists()


def test_a_large_folder_does_not_take_forever(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, later: Callable[[float], None]
) -> None:
    old = make(tmp_path / "Temp" / "old.tmp", 100)
    later(0 if sys.platform == "win32" else 100)
    monkeypatch.setattr(temp_files, "MAX_SECONDS", -1)
    assert temp_files.clear([old.parent], 7).files_deleted == 0


def test_only_shared_temporary_folders_are_cleaned() -> None:
    names = [str(folder).lower() for folder in temp_files.folders()]
    if sys.platform == "win32":
        assert len(names) == 1
        assert names[0].endswith("\\windows\\temp")
    else:
        assert names == ["/tmp", "/var/tmp"]  # noqa: S108 - names only
