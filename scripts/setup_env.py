"""Create .env from .env.example with random local passwords. Uses only the standard library."""

import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    target = ROOT / ".env"
    template = (ROOT / ".env.example").read_text(encoding="utf-8")
    lines = [
        # Hexadecimal, so the values are safe inside connection URLs.
        line.removesuffix("generate") + secrets.token_hex(24)
        if line.endswith("=generate")
        else line
        for line in template.splitlines()
    ]
    try:
        # Mode "x" never overwrites: new passwords would not match an existing database volume.
        with target.open("x", encoding="utf-8", newline="\n") as file:
            file.write("\n".join(lines) + "\n")
    except FileExistsError:
        print(".env already exists; left unchanged.")
        return 0
    target.chmod(0o600)
    print("Created .env with random local passwords.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
