import ast
import json
import socket
import sys
from pathlib import Path

import autopilot_agent
import pytest
from autopilot_agent import cli, collectors, identity
from autopilot_agent.client import check_url
from autopilot_agent.processes import ProcessReader
from autopilot_process_catalog import CATALOG


def test_check_succeeds_on_this_platform(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["check"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["system"] == sys.platform
    assert report["protocol_version"] == 1


def test_check_fails_on_an_unsupported_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(identity, "os_family", lambda: None)
    assert cli.main(["check"]) == 1


def test_check_does_not_identify_the_computer() -> None:
    assert socket.gethostname() not in json.dumps(cli.environment_report())


def test_real_readings_on_this_computer() -> None:
    shown = json.loads(json.dumps(cli.show()))
    sample = shown["sample"]
    assert 0 < sample["memory_percent"] <= 100
    assert 0 <= sample["cpu_percent"] <= 100
    assert sample["volumes"][0]["name"] == "system"
    assert {r["process_key"] for r in shown["system_processes_if_selected"]} <= set(CATALOG)
    # Neither mount points nor process names appear.
    text = json.dumps([sample, shown["system_processes_if_selected"]])
    for hint in (":\\\\", "/home", ".exe", "python"):
        assert hint not in text


def test_the_fingerprint_is_stable_and_reveals_nothing() -> None:
    value = identity.fingerprint()
    assert value == identity.fingerprint()
    assert len(value) == len("sha256:") + 64


def test_unselected_processes_are_not_read() -> None:
    reader = ProcessReader()
    assert reader.read([]) == []
    assert reader.read(["chrome", "explorer.exe"]) == []
    assert {r.process_key for r in reader.read(["time_service"])} <= {"time_service"}


def test_usage_is_reported_only_where_the_catalog_allows_it() -> None:
    reader = ProcessReader()
    reader.read(CATALOG)
    for reading in reader.read(CATALOG):
        if not CATALOG[reading.process_key].reports_usage:
            assert reading.cpu_percent is None and reading.memory_bytes is None


def test_hardware_ids() -> None:
    def table(uuid: bytes) -> bytes:
        bios = bytes([0, 6, 0, 0, 1, 0]) + b"Maker\x00\x00"
        system = bytes([1, 27, 1, 0, 0, 0, 0, 0]) + uuid + bytes(3) + b"Model\x00\x00"
        return bios + system

    real = bytes(range(1, 17))
    assert identity.system_uuid(table(real)) == real
    for shared in (bytes(16), b"\xff" * 16, bytes.fromhex("00020003000400050006000700080009")):
        assert identity.system_uuid(table(shared)) is None
    for damaged in (b"", b"\x01", bytes([1, 0, 0, 0]), table(real)[:20]):
        assert identity.system_uuid(damaged) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://lab.example.com",
        "http://localhost.example.com",
        "https://user:pass@lab.example.com",
        "https://lab.example.com/path",
        "ftp://lab.example.com",
        "lab.example.com",
    ],
)
def test_only_encrypted_servers_are_accepted(url: str) -> None:
    with pytest.raises(ValueError):
        check_url(url)


def test_accepted_server_addresses() -> None:
    assert check_url("https://lab.example.com/") == "https://lab.example.com"
    assert check_url("http://127.0.0.1:8000") == "http://127.0.0.1:8000"


@pytest.mark.skipif(sys.platform == "win32", reason="Linux only")
def test_removable_and_system_mounts_are_skipped(monkeypatch: pytest.MonkeyPatch) -> None:
    from collections import namedtuple

    part = namedtuple("part", "device mountpoint opts")
    parts = [
        part("/dev/sdb1", "/media/asha/USB", "rw"),
        part("/dev/loop1", "/snap/core", "ro"),
        part("/dev/sda1", "/boot/efi", "rw"),
        part("/dev/sda9", "/etc/hostname", "rw"),
    ]
    monkeypatch.setattr(collectors.psutil, "disk_partitions", lambda: parts)
    assert collectors._linux_mounts() == ("/", [])


def test_the_agent_has_no_code_that_could_run_commands() -> None:
    """Monitoring must stay read-only. Execution, if ever approved, is a separate program."""
    forbidden = {
        "subprocess", "system", "popen", "Popen", "startfile", "exec", "eval", "compile",
        "kill", "terminate", "suspend", "nice", "send_signal", "ShellExecuteW", "__import__",
        "cmdline", "username", "users", "open_files", "net_connections", "exe", "cwd",
    }  # fmt: skip
    folder = Path(autopilot_agent.__file__).parent
    files = list(folder.glob("**/*.py"))
    assert len(files) > 5
    for file in files:
        for node in ast.walk(ast.parse(file.read_text(encoding="utf-8"))):
            names = set()
            if isinstance(node, ast.Attribute):
                names = {node.attr}
            elif isinstance(node, ast.Name):
                names = {node.id}
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names = {alias.name for alias in node.names} | {getattr(node, "module", "")}
            assert not names & forbidden, (file.name, names & forbidden)
            assert not any(str(n).startswith(("spawn", "execv")) for n in names)
