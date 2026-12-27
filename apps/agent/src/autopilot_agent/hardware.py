"""Recognises a Linux computer, even after its network cards or addresses change.

The firmware's identifiers are the best ones, but only root may read them. The
agent never runs as root: systemd reads them and hands them to the service.
Where they are missing, the computer is recognised by the addresses that its
network cards got in the factory. Randomised Wi-Fi addresses are never used.

Everything is hashed here. No identifier leaves this module, or the computer.
"""

import hashlib
import os
import re
import socket
import struct
import sys
from collections.abc import Mapping
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel

ROOT = Path("/")
# Names of systemd credentials, which are also the names of the kernel's files.
FIRMWARE = ("product_uuid", "product_serial", "board_serial")
MAX_CARDS = 16
_SHARED_UUIDS = {
    # Shipped by some makers on every unit, in both byte orders.
    "00020003-0004-0005-0006-000700080009",
    "03000200-0400-0500-0006-000700080009",
    "12345678-1234-5678-90ab-cddeefaabbcc",
}
_EMPTY_SERIALS = (
    r"(?i)to ?be ?filled.*|default ?string|.*serial ?(number|no)?|unknown|invalid|none|oem|empty"
    r"|not ?(specified|applicable|available|present)|0?123456789.*"
)


class Hardware(BaseModel):
    """Hashes of what identifies this computer. Kept locally and never sent."""

    # Which identifiers exist, and their hashes.
    firmware: dict[str, str] = {}
    cards: list[str] = []
    machine: str | None = None

    def fingerprint(self) -> str:
        """What the server knows the computer by. Decided once, at enrollment."""
        if self.firmware:
            # Alone, so the computer is still recognised after it was reinstalled.
            parts = [f"{kind}={value}" for kind, value in sorted(self.firmware.items())]
        elif self.machine or self.cards:
            # Together, so neither a copied disk nor a shared address gives the same result.
            parts = [f"machine={self.machine}", *(f"card={card}" for card in sorted(self.cards))]
        else:
            raise OSError("This computer has nothing that identifies it, not even a machine ID.")
        return "sha256:" + _hash("fingerprint-v2", *parts)

    def same_computer(self, now: "Hardware") -> bool:
        """Whether `now` is the computer that this was saved on, and not one with a copied disk."""
        if common := self.firmware.keys() & now.firmware.keys():
            return all(self.firmware[kind] == now.firmware[kind] for kind in common)
        if self.cards:
            # One card is enough, so others can be added, removed or replaced.
            return not set(self.cards).isdisjoint(now.cards)
        return self.machine is not None and self.machine == now.machine

    def updated(self, now: "Hardware") -> "Hardware":
        """Remember new parts of the same computer, so later changes are recognised too."""
        cards = now.cards + [card for card in self.cards if card not in now.cards]
        return Hardware(
            firmware=self.firmware | now.firmware,
            cards=cards[:MAX_CARDS],
            machine=now.machine or self.machine,
        )

    @property
    def copies_are_noticed(self) -> bool:
        return bool(self.firmware or self.cards)


def _hash(*parts: str) -> str:
    return hashlib.sha256("|".join(("autopilot", *parts)).encode()).hexdigest()


def _usable(kind: str, value: str) -> str | None:
    """Leave out placeholders, which many computers have in common."""
    value = value.strip().strip("\x00")
    if kind == "product_uuid":
        try:
            uuid = str(UUID(value))
        except ValueError:
            return None
        repeated = len(set(uuid.replace("-", ""))) == 1 or len(set(UUID(uuid).bytes)) == 1
        return None if repeated or uuid in _SHARED_UUIDS else uuid
    plain = re.sub(r"[\W_]", "", value).lower()
    if len(plain) < 5 or len(set(plain)) < 3 or re.fullmatch(_EMPTY_SERIALS, value):
        return None
    return plain


def _read(path: Path) -> str:
    try:
        return path.read_bytes()[:4096].decode("ascii", "replace")
    except OSError:
        return ""


def _firmware(root: Path, environment: Mapping[str, str]) -> dict[str, str]:
    given = environment.get("CREDENTIALS_DIRECTORY")
    found = {
        # Directly readable only for root, as in a test on a spare computer.
        kind: (_read(Path(given) / kind) if given else "")
        or _read(root / "sys/class/dmi/id" / kind)
        for kind in FIRMWARE
    }
    # Boards without SMBIOS, such as a Raspberry Pi.
    found["device_serial"] = _read(root / "sys/firmware/devicetree/base/serial-number")
    usable = {kind: _usable(kind, value) for kind, value in found.items()}
    return {kind: _hash("firmware", kind, value) for kind, value in usable.items() if value}


def factory_address(card: str) -> bytes | None:
    """The address that a network card was made with, whatever it uses now."""
    if sys.platform != "linux":
        return None
    import array
    import fcntl

    size = 32
    reply = array.array("B", struct.pack("II", 0x20, size) + bytes(size))  # ETHTOOL_GPERMADDR
    request = struct.pack("16sP", card.encode()[:15], reply.buffer_info()[0])
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as any_socket:
            fcntl.ioctl(any_socket, 0x8946, request)  # SIOCETHTOOL
    except OSError:
        return None
    length = struct.unpack_from("I", reply, 4)[0]
    address = reply.tobytes()[8 : 8 + min(length, size)]
    return address if len(set(address)) > 1 else None


def built_in_cards(root: Path) -> list[str]:
    """Names of the network cards inside. USB adapters move between computers."""
    names = []
    for card in (root / "sys/class/net").glob("*"):
        device = os.path.realpath(card / "device")
        if "/pci" in device and "/usb" not in device:
            names.append(card.name)
    return names


def _cards(root: Path) -> list[str]:
    addresses = (factory_address(name) for name in built_in_cards(root))
    return sorted({_hash("card", address.hex()) for address in addresses if address})


def read(root: Path = ROOT, environment: Mapping[str, str] = os.environ) -> Hardware:
    machine = _read(root / "etc/machine-id").strip()
    return Hardware(
        firmware=_firmware(root, environment),
        cards=_cards(root),
        # Copied along with a disk, and "uninitialized" in a prepared image.
        machine=_hash("machine", machine) if re.fullmatch(r"[0-9a-f]{32}", machine) else None,
    )
