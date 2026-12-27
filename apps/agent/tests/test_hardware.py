"""Linux computers stay recognisable, and copies of their disks do not pass for them."""

import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from autopilot_agent import cli, hardware, identity
from autopilot_agent.client import Client
from autopilot_agent.store import Identity
from autopilot_contracts import EnrollResponse, HeartbeatResponse

UUID_A = "4c4c4544-0051-3010-8052-b4c04f4e3732"
UUID_B = "4c4c4544-0051-3010-8052-b4c04f4e3733"
WIRED, WIFI, NEW = (
    b"\x00\x1e\x06\x01\x02\x03",
    b"\x3c\x58\xc2\x01\x02\x03",
    b"\x00\x1b\x21\x01\x02\x03",
)


class Computer:
    """A pretended Linux computer. `cards` maps names to factory addresses."""

    def __init__(self, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.root = root
        self.cards: dict[str, bytes | None] = {"eno1": WIRED, "wlp2s0": WIFI}
        self.write("etc/machine-id", "0123456789abcdef0123456789abcdef\n")
        monkeypatch.setattr(hardware, "built_in_cards", lambda _: list(self.cards))
        monkeypatch.setattr(hardware, "factory_address", lambda name: self.cards[name])

    def write(self, path: str, content: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def firmware(self, **values: str) -> None:
        """What systemd hands to the service."""
        for kind in hardware.FIRMWARE:
            self.write(f"credentials/{kind}", values.get(kind, "none"))

    def read(self) -> hardware.Hardware:
        return hardware.read(self.root, {"CREDENTIALS_DIRECTORY": str(self.root / "credentials")})


@pytest.fixture
def pc(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Computer:
    return Computer(tmp_path / "pc", monkeypatch)


def test_firmware_identifies_a_computer_whatever_else_changes(pc: Computer) -> None:
    pc.firmware(product_uuid=UUID_A, board_serial="/7XQ2/CN1296/")
    before = pc.read()
    pc.cards = {"enp5s0": NEW}
    pc.write("etc/machine-id", "f" * 32)
    after = pc.read()
    # Also after a reinstallation, which changes the machine ID and has no saved record.
    assert after.fingerprint() == before.fingerprint()
    assert before.same_computer(after)


def test_a_copied_disk_is_a_different_computer(pc: Computer) -> None:
    pc.firmware(product_uuid=UUID_A)
    original = pc.read()
    # Everything on the disk is the same, and even a network card was moved over.
    pc.firmware(product_uuid=UUID_B)
    copy = pc.read()
    assert not original.same_computer(copy)
    assert copy.fingerprint() != original.fingerprint()


def test_a_copied_disk_is_noticed_without_firmware(pc: Computer) -> None:
    original = pc.read()
    pc.cards = {"eno1": NEW}
    copy = pc.read()
    assert copy.machine == original.machine
    assert not original.same_computer(copy)
    assert copy.fingerprint() != original.fingerprint()
    pc.cards = {}
    assert not original.same_computer(pc.read())


def test_without_firmware_one_remaining_card_is_enough(pc: Computer) -> None:
    saved = pc.read()
    pc.cards = {"wlp2s0": WIFI, "enp5s0": NEW}
    now = pc.read()
    assert saved.same_computer(now)
    # The new card is remembered, so the last old one can go later.
    saved = saved.updated(now)
    pc.cards = {"enp5s0": NEW}
    assert saved.same_computer(pc.read())


def test_firmware_that_appears_or_disappears_changes_nothing(pc: Computer) -> None:
    weak = pc.read()
    pc.firmware(product_uuid=UUID_A)
    strong = pc.read()
    assert weak.same_computer(strong) and strong.same_computer(weak)
    # Once known, it decides alone.
    saved = weak.updated(strong)
    pc.firmware(product_uuid=UUID_B)
    assert not saved.same_computer(pc.read())
    # An update of the firmware may fill in a serial number that was missing.
    pc.firmware(product_uuid=UUID_A, product_serial="PF3K9X2L")
    assert strong.same_computer(pc.read())


@pytest.mark.parametrize(
    "values",
    [
        {"product_uuid": "03000200-0400-0500-0006-000700080009"},
        {"product_uuid": "00000000-0000-0000-0000-000000000000"},
        {"product_uuid": "ffffffff-ffff-ffff-ffff-ffffffffffff"},
        {"product_uuid": "Not Settable"},
        {"product_serial": "To Be Filled By O.E.M.", "board_serial": "Default string"},
        {"product_serial": "System Serial Number", "board_serial": "Not Specified"},
        {"product_serial": "0123456789", "board_serial": "00000000"},
        {"product_serial": "None", "board_serial": "..........."},
        {"product_serial": "123456789", "board_serial": "\u00ff\u00ff"},
    ],
)
def test_identifiers_that_many_computers_share_are_ignored(
    pc: Computer, values: dict[str, str]
) -> None:
    pc.firmware(**values)
    assert pc.read().firmware == {}


def test_serials_separate_computers_with_the_same_uuid(pc: Computer) -> None:
    pc.firmware(product_uuid=UUID_A, board_serial="BSS-0123456781")
    first = pc.read()
    pc.firmware(product_uuid=UUID_A, board_serial="BSS-0123456782")
    second = pc.read()
    assert first.fingerprint() != second.fingerprint()
    assert not first.same_computer(second)


def test_missing_identifiers(pc: Computer) -> None:
    pc.cards = {"eth0": None}
    only_machine = pc.read()
    assert not only_machine.copies_are_noticed
    assert only_machine.same_computer(pc.read())
    pc.write("etc/machine-id", "a" * 32)
    assert not only_machine.same_computer(pc.read())
    pc.write("etc/machine-id", "uninitialized\n")
    with pytest.raises(OSError, match="nothing that identifies"):
        pc.read().fingerprint()


def test_a_board_without_smbios(pc: Computer) -> None:
    pc.write("sys/firmware/devicetree/base/serial-number", "10000000a1b2c3d4\x00")
    assert list(pc.read().firmware) == ["device_serial"]


def test_nothing_readable_is_kept_or_sent(pc: Computer) -> None:
    pc.firmware(product_uuid=UUID_A, product_serial="PF3K9X2L")
    found = pc.read()
    kept = found.model_dump_json() + found.fingerprint()
    for secret in (
        UUID_A,
        UUID_A.replace("-", ""),
        "PF3K9X2L",
        WIRED.hex(),
        WIFI.hex(),
        "012345678",
    ):
        assert secret.lower() not in kept.lower()


@pytest.mark.skipif(sys.platform != "linux", reason="Linux only")
def test_only_built_in_cards_count(tmp_path: Path) -> None:
    network = tmp_path / "sys/class/net"
    for name, device in {
        "eno1": "pci0000:00/0000:00:1f.6",
        "enx00": "pci0000:00/0000:00:14.0/usb1/1-2",
        "docker0": "virtual/net/docker0",
    }.items():
        target = tmp_path / "sys/devices" / device
        target.mkdir(parents=True)
        (network / name).mkdir(parents=True)
        os.symlink(target, network / name / "device")
    assert hardware.built_in_cards(tmp_path) == ["eno1"]


@pytest.mark.skipif(sys.platform != "linux", reason="Linux only")
def test_the_kernel_is_asked_for_factory_addresses() -> None:
    # The loopback device has none, and a missing one is no error.
    assert hardware.factory_address("lo") is None
    assert hardware.factory_address("missing0") is None


# --- The whole agent ---


@pytest.fixture
def linux(pc: Computer, monkeypatch: pytest.MonkeyPatch) -> Computer:
    """Run the agent as if this were that computer, also on Windows."""
    real = hardware.read
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 1000, raising=False)
    monkeypatch.setattr(cli, "prepare_folder", lambda _: None)  # Windows has no such modes.
    monkeypatch.setattr(
        hardware,
        "read",
        lambda: real(pc.root, {"CREDENTIALS_DIRECTORY": str(pc.root / "credentials")}),
    )
    return pc


class Server:
    """Remembers one fingerprint, as the real server does."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.enrolled = ""
        self.seen: list[str] = []
        monkeypatch.setattr(Client, "post", lambda client, *args, **_: self.post(client, *args))

    def post(self, client: Any, path: str, body: Any, reply: Any) -> Any:
        fingerprint = client._headers["X-Agent-Fingerprint"]
        self.seen.append(fingerprint)
        if path == "/enroll":
            self.enrolled = body.fingerprint_hash
            return EnrollResponse(
                computer_id="c", org_id="o", credential="ald_x", server_time="2026-12-27T09:00:00Z"
            )
        if fingerprint != self.enrolled:
            raise cli.Refused(409, "identity_conflict", "Another computer uses this identity.")
        return HeartbeatResponse.model_validate(
            {"server_time": "2026-12-27T09:00:00Z", "monitoring_enabled": False, "config": {}}
        )


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Server:
    return Server(monkeypatch)


def run_once(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from autopilot_agent.runner import Runner

    def run(runner: Runner, _: threading.Event) -> None:
        runner.step()

    monkeypatch.setattr(Runner, "run", run)
    monkeypatch.setattr(cli.signal, "signal", lambda *_: None)
    cli.run(folder, log_file=False)


@pytest.fixture
def folder(tmp_path: Path) -> Path:
    folder = tmp_path / "data"
    folder.mkdir(mode=0o700)
    return folder


def test_an_enrolled_computer_survives_new_cards_but_a_copy_does_not(
    linux: Computer, server: Server, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(cli.TOKEN_VARIABLE, "ale_" + "x" * 43)
    cli.enroll(folder, "https://lab.example.com", replace=False)
    linux.cards = {"wlp2s0": WIFI, "enp5s0": NEW}
    run_once(folder, monkeypatch)
    linux.cards = {"enp5s0": NEW}
    run_once(folder, monkeypatch)
    assert set(server.seen) == {server.enrolled}

    record = Identity.path(folder).read_text()
    linux.cards = {"eno1": b"\x00\x1e\x06\x09\x09\x09"}
    run_once(folder, monkeypatch)
    assert server.seen[-1] != server.enrolled
    # The copy learns nothing that would let it pass later.
    assert Identity.path(folder).read_text() == record


def test_an_older_enrollment_is_carried_over(
    linux: Computer, server: Server, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(identity, "_old_linux_hardware_id", lambda: "network:aa,bb")
    server.enrolled = identity._first_version("network:aa,bb")
    Identity(server_url="https://x.example", computer_id="c", credential="s").save(folder)
    linux.firmware(product_uuid=UUID_A)
    run_once(folder, monkeypatch)
    # From now on, a new Wi-Fi address changes nothing.
    monkeypatch.setattr(identity, "_old_linux_hardware_id", lambda: "network:aa,cc")
    run_once(folder, monkeypatch)
    assert server.seen == [server.enrolled] * 2
    linux.firmware(product_uuid=UUID_B)
    run_once(folder, monkeypatch)
    assert server.seen[-1] != server.enrolled


def test_an_older_enrollment_is_carried_over_only_if_the_server_agrees(
    linux: Computer, server: Server, folder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.enrolled = "sha256:" + "0" * 64
    monkeypatch.setattr(identity, "_old_linux_hardware_id", lambda: "network:copy")
    Identity(server_url="https://x.example", computer_id="c", credential="s").save(folder)
    run_once(folder, monkeypatch)
    assert json.loads(Identity.path(folder).read_text())["hardware"] is None


def test_windows_is_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(identity, "_windows_hardware_id", lambda: "smbios:" + "ab" * 16)
    # Calculated with the version before this change.
    expected = "sha256:9c6a8f1adae9ffaea069270beb157a3be705fb99a229b9e40c23c57b840534c4"
    assert identity.fingerprint() == expected
    saved = Identity(server_url="https://x", computer_id="c", credential="s")
    assert identity.enrolled_fingerprint(saved) == (expected, None)
