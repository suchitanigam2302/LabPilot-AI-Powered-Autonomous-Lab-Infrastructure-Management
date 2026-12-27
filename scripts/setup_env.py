"""Create or complete .env, or .env.production with --production, with random passwords.

Safe to run again. Uses only the standard library.
"""

import os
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
    name = ".env.production" if "--production" in sys.argv[1:] else ".env"
    target = ROOT / name
    template = (ROOT / f"{name}.example").read_text(encoding="utf-8").splitlines()
    if not target.exists():
        # Private from the start, not only after it was written.
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(map(fill, template)) + "\n")
        print(f"Created {name} with random passwords.")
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
        print(f"Added to {name}:", ", ".join(line.split("=", 1)[0] for line in missing))
    else:
        print(f"{name} is up to date.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
