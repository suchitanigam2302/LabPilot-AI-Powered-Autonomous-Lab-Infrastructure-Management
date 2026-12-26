"""Create or complete .env with random local passwords.

Safe to run again. Uses only the standard library.
"""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def fill(line: str) -> str:
    # Hexadecimal, so the values are safe inside connection URLs.
    if line.endswith("=generate"):
        return line.removesuffix("generate") + secrets.token_hex(24)
    return line


def main() -> int:
    target = ROOT / ".env"
    template = (ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
    if not target.exists():
        with target.open("x", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(map(fill, template)) + "\n")
        target.chmod(0o600)
        print("Created .env with random local passwords.")
        return 0

    # Never change existing values: new passwords would not match the database volume.
    current = target.read_text(encoding="utf-8")
    known = {line.split("=", 1)[0] for line in current.splitlines() if "=" in line}
    missing = [
        fill(line)
        for line in template
        if "=" in line and not line.startswith("#") and line.split("=", 1)[0] not in known
    ]
    if missing:
        with target.open("a", encoding="utf-8", newline="\n") as file:
            file.write(("" if current.endswith("\n") else "\n") + "\n".join(missing) + "\n")
        print("Added to .env:", ", ".join(line.split("=", 1)[0] for line in missing))
    else:
        print(".env is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
