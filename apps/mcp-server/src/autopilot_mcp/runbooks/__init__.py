"""Short guides, reviewed like code because the AI treats them as trusted.

The names below are a fixed index. A name from a client is only looked up
here, and never becomes part of a file path.
"""

from importlib.resources import files

RUNBOOKS = {
    "high-cpu": "Processor busy for a long time",
    "high-memory": "Memory nearly full",
    "disk-full": "Drive nearly full",
    "computer-offline": "Computer not reporting",
    "service-down": "A system service is not running",
}


def read(slug: str) -> str | None:
    if slug not in RUNBOOKS:
        return None
    return files(__package__).joinpath(f"{slug}.md").read_text(encoding="utf-8")
