"""Builds the agent's installer for this operating system in dist/installers.

    uv run python apps/agent/packaging/build.py

Windows also needs WiX: dotnet tool install --global wix --version 5.0.2
Each installer contains its own Python, so lab computers need nothing else.
"""

import argparse
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
DIST = ROOT / "dist"

# Update both together, at least with every security release of Python.
# Hashes: https://github.com/astral-sh/python-build-standalone/releases
RUNTIME = "3.12.16+20261215"
RUNTIMES = {
    "win32": (
        "x86_64-pc-windows-msvc",
        "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da",
    ),
    "linux": (
        "x86_64-unknown-linux-gnu",
        "482ab7e324d42b0701f9ae88a8a86e9591b84a9a89d69e91d760796474609aad",
    ),
}
# Parts of Python that the agent never uses. Less to install, and less to misuse.
UNUSED = (
    "include", "libs", "share", "tcl", "Scripts", "lib/pkgconfig", "lib/tcl*", "lib/tk*",
    "lib/itcl*", "lib/thread[0-9]*", "lib/libtcl*", "lib/libtk*", "lib/libpython*", "DLLs/tcl*",
    "DLLs/tk*", "DLLs/_tkinter*", "DLLs/_test*", "bin/*config*", "bin/pip*", "bin/idle*",
    "bin/pydoc*", "bin/2to3*",
)  # fmt: skip
UNUSED_MODULES = (
    "ensurepip", "idlelib", "lib2to3", "pydoc_data", "test", "tkinter", "turtledemo", "turtle.py",
    "venv", "site-packages/*", "config-3.12-*", "lib-dynload/_tkinter*", "lib-dynload/_test*",
)  # fmt: skip
PACKAGES = ("autopilot-contracts", "autopilot-process-catalog", "autopilot-agent")


def run(*command: str | Path, cwd: Path = ROOT) -> None:
    subprocess.run([str(part) for part in command], check=True, cwd=cwd)  # noqa: S603


def digest(file: Path) -> str:
    with file.open("rb") as opened:
        return hashlib.file_digest(opened, "sha256").hexdigest()


def runtime() -> Path:
    system, expected = RUNTIMES[sys.platform]
    name = f"cpython-{RUNTIME}-{system}-install_only_stripped.tar.gz"
    file = DIST / "cache" / name
    if not file.exists():
        file.parent.mkdir(parents=True, exist_ok=True)
        release = RUNTIME.partition("+")[2]
        url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{release}/"
        partial = file.with_suffix(".partial")
        urllib.request.urlretrieve(url + name.replace("+", "%2B"), partial)  # noqa: S310
        partial.replace(file)
    if digest(file) != expected:
        raise SystemExit(f"{file} is not the expected file. Delete it and try again.")
    return file


def remove(folder: Path, patterns: tuple[str, ...]) -> None:
    for pattern in patterns:
        for path in list(folder.glob(pattern)):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink()


def stage(work: Path) -> Path:
    """A Python that holds the agent and little else."""
    with tarfile.open(runtime()) as archive:
        archive.extractall(work, filter="data")  # Creates the folder "python".
    python = work / "python"
    windows = sys.platform == "win32"
    modules = python / ("Lib" if windows else "lib/python3.12")
    program = python / ("python.exe" if windows else "bin/python3.12")
    remove(python, UNUSED)
    remove(modules, UNUSED_MODULES)

    packages = modules / "site-packages"
    install = ("uv", "pip", "install", "--quiet", "--python", program, "--target", packages,
               "--link-mode", "copy", "--no-deps")  # fmt: skip
    requirements = work / "requirements.txt"
    # Exact versions with hashes, so altered downloads are refused.
    run("uv", "export", "--quiet", "--package", "autopilot-agent", "--no-dev",
        "--no-emit-workspace", "--output-file", requirements)  # fmt: skip
    run(*install, "--require-hashes", "--only-binary", ":all:", "-r", requirements)
    wheels = work / "wheels"
    for package in PACKAGES:
        run("uv", "build", "--quiet", "--wheel", "--package", package, "--out-dir", wheels)
    run(*install, "--offline", *wheels.glob("*.whl"))
    remove(packages, ("bin", "Scripts", ".lock", "psutil/tests"))

    # The agent cannot write here, so its modules are compiled now.
    run(program, "-I", "-m", "compileall", "-q", "--invalidation-mode", "unchecked-hash", modules)
    run(program, "-I", "-B", "-m", "autopilot_agent", "check")
    return python


def build_msi(python: Path, version: str, out: Path) -> Path:
    file = out / f"autopilot-agent-{version}-x64.msi"
    run("wix", "extension", "add", "WixToolset.Util.wixext/5.0.2", cwd=python.parent)
    run(
        "wix", "build", HERE / "windows" / "agent.wxs", "-arch", "x64",
        "-ext", "WixToolset.Util.wixext", "-d", f"Version={version}", "-d", f"Python={python}",
        "-d", f"Here={HERE / 'windows'}", "-pdbtype", "none", "-o", file,
        cwd=python.parent,
    )  # fmt: skip
    return file


def build_deb(python: Path, version: str, out: Path) -> Path:
    root = python.parent / "root"
    files = HERE / "linux"
    (root / "opt").mkdir(parents=True)
    python.rename(root / "opt" / "autopilot-agent")
    for source, target, mode in (
        ("autopilot-agent.service", "usr/lib/systemd/system/autopilot-agent.service", 0o644),
        ("autopilot-agent", "usr/bin/autopilot-agent", 0o755),
        ("postinst", "DEBIAN/postinst", 0o755),
        ("prerm", "DEBIAN/prerm", 0o755),
        ("postrm", "DEBIAN/postrm", 0o755),
    ):
        (root / target).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(files / source, root / target)
        (root / target).chmod(mode)
    size = sum(f.lstat().st_size for f in root.rglob("*") if not f.is_dir()) // 1024
    control = (files / "control").read_text().format(version=version, size=size)
    (root / "DEBIAN" / "control").write_text(control)
    run("chmod", "-R", "u=rwX,go=rX", root)
    file = out / f"autopilot-agent_{version}_amd64.deb"
    run("dpkg-deb", "--root-owner-group", "-Zxz", "--build", root, file)
    return file


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", help="only to test upgrades")
    chosen = parser.parse_args().version
    if sys.platform not in RUNTIMES:
        raise SystemExit("Installers can be built only on Windows and Linux.")
    source = (ROOT / "apps/agent/src/autopilot_agent/__init__.py").read_text(encoding="utf-8")
    found = re.search(r'__version__ = "(\d+\.\d+\.\d+)"', source)
    if not found:
        raise SystemExit("The agent's version must look like 1.2.3.")
    # Files of the project may be used by two systems at once, for example with Docker.
    work = Path(os.environ.get("BUILD_DIR", DIST / "build")) / sys.platform
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    out = DIST / "installers"
    out.mkdir(parents=True, exist_ok=True)
    build = build_msi if sys.platform == "win32" else build_deb
    file = build(stage(work), chosen or found[1], out)
    print(f"{file.relative_to(ROOT)}  {file.stat().st_size / 1e6:.0f} MB  sha256:{digest(file)}")


if __name__ == "__main__":
    main()
