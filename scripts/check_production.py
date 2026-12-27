"""Starts the production setup under a name of its own, checks it, and removes it again.

    uv run python scripts/check_production.py [--browser] [--keep]

It listens on this computer only, uses passwords of its own, and never touches another
deployment. It includes a backup and a restore into a second, empty database.
"""

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from http.client import HTTPResponse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).parent))
from setup_env import ROOT, fill

PROJECT = "labpilot-check"
WEB = "https://localhost:18443"
PASSWORD = "correct horse battery"  # noqa: S105 - for the throwaway stack
SECRET_NAMES = ("PASSWORD", "SECRET", "_URL=postgres")


class Stack:
    def __init__(self, folder: Path) -> None:
        self.env_file = folder / "env"
        self.backups = folder / "backups"
        self.backups.mkdir()
        self.backups.chmod(0o777)  # The container's account differs from ours.
        template = (ROOT / ".env.production.example").read_text(encoding="utf-8").splitlines()
        self.values = dict(
            line.split("=", 1) for line in map(fill, template) if re.match(r"[A-Z_]+=", line)
        ) | {
            "PROJECT": PROJECT,
            "VERSION": "check",
            "SITE_ADDRESS": "localhost",
            "WEB_URL": WEB,
            "BIND_ADDRESS": "127.0.0.1",
            "HTTP_PORT": "18080",
            "HTTPS_PORT": "18443",
            "EDGE_SUBNET": "10.213.48.0/24",
            "BACKUP_DIR": self.backups.as_posix(),
            "WATCH_SECONDS": "2",
        }
        self.write()

    def write(self) -> None:
        lines = [f"{key}={value}" for key, value in self.values.items()]
        self.env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.env_file.chmod(0o600)

    def compose(self, *arguments: str, stdin: str | None = None, check: bool = True) -> str:
        command = ["docker", "compose", "--env-file", str(self.env_file)]
        command += ["-f", "compose.production.yaml", "-f", "compose.production-db.yaml"]
        # The shell's own variables win over the file, so none of them may get through.
        env = {key: value for key, value in os.environ.items() if key not in self.values}
        done = subprocess.run(  # noqa: S603 - fixed program
            command + list(arguments),
            cwd=ROOT,
            env=env,
            input=stdin,
            capture_output=True,
            encoding="utf-8",
        )
        if check and done.returncode:
            raise SystemExit(f"FAILED: {' '.join(arguments)}\n{done.stdout}{done.stderr}")
        return done.stdout


def check(what: str, passed: bool, detail: object = "") -> None:
    if not passed:
        raise SystemExit(f"FAILED: {what} {detail}")
    print(f"ok: {what}", flush=True)


class Browser:
    """Trusts only the certificate authority that the test proxy made for itself."""

    def __init__(self, authority: str) -> None:
        class NoRedirects(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *_: Any) -> None:
                return None

        self._open = urllib.request.build_opener(
            NoRedirects,
            urllib.request.HTTPSHandler(context=ssl.create_default_context(cadata=authority)),
        )
        self.cookie = ""

    def ask(self, url: str, body: object = None, **headers: str) -> HTTPResponse | Any:
        data = json.dumps(body).encode() if body is not None else None
        sent = {"Origin": WEB, "Content-Type": "application/json", "Cookie": self.cookie} | headers
        request = urllib.request.Request(  # noqa: S310 - our own addresses
            url if "://" in url else WEB + url, data=data, headers=sent
        )
        try:
            return self._open.open(request, timeout=20)
        except urllib.error.HTTPError as error:
            return error


def check_web(web: Browser) -> None:
    redirect = web.ask("http://localhost:18080/")
    check("plain HTTP leads to HTTPS", redirect.status == 308, redirect.status)
    page = web.ask("/orgs/some-id/labs")
    html = page.read().decode()
    check("every page of the app opens", page.status == 200 and 'id="root"' in html)
    policy = page.headers["Content-Security-Policy"] or ""
    check(
        "only our own scripts may run, and nobody may embed the app",
        "script-src 'self'" in policy
        and "unsafe" not in policy
        and "frame-ancestors 'none'" in policy,
        policy,
    )
    check("browsers stay on HTTPS", "max-age=31536000" in page.headers["Strict-Transport-Security"])
    script = re.search(r'src="(/assets/[^"]+\.js)"', html)
    asset = web.ask(script[1]) if script else page
    check("scripts are built and cached", "immutable" in asset.headers.get("Cache-Control", ""))
    check("missing files are not pages", web.ask("/assets/none.js").status == 404)
    answer = web.ask("/api/v1/me")
    check("the API answers", json.loads(answer.read())["code"] == "not_authenticated")
    check("API answers are not cached", answer.headers["Cache-Control"] == "no-store")
    check("agents are let through", web.ask("/agent/v1/heartbeat", {}).status in (401, 422))
    for path in ("/internal/v1/jwks.json", "/ai/v1/computers", "/internal", "/%69nternal/v1/x"):
        check(f"{path} is not public", web.ask(path).status == 404)
    check("the API description is not public", 'id="root"' in web.ask("/docs").read().decode())


def check_sign_in(stack: Stack, web: Browser) -> None:
    output = stack.compose(
        "run", "--rm", "admin", "create-organization", "--name", "Check College",
        "--admin-email", "ada@example.com",
    )  # fmt: skip
    link = re.search(rf"{WEB}/invite#(\S+)", output)
    check("an operator can invite the first administrator", link is not None, output)
    if link is None:
        return
    body = {"token": link[1], "display_name": "Ada Admin", "password": PASSWORD}
    joined = web.ask("/api/v1/invitations/accept", body, **{"X-Forwarded-For": "192.0.2.66"})
    cookie = joined.headers["Set-Cookie"] or ""
    check(
        "the session cookie is protected",
        cookie.startswith("__Host-session=") and "Secure" in cookie and "HttpOnly" in cookie,
        joined.status,
    )
    web.cookie = cookie.partition(";")[0]
    [session] = json.loads(web.ask("/api/v1/me/sessions").read())
    proxy = stack.compose("exec", "-T", "proxy", "hostname", "-i").split()
    check(
        "the real address is recorded, not an invented one or the proxy's",
        session["ip"] not in ("192.0.2.66", *proxy),
        session["ip"],
    )


def check_failures(stack: Stack, web: Browser) -> None:
    first = stack.compose("ps", "--quiet", "api").split()[0]
    subprocess.run(["docker", "kill", first], check=True, capture_output=True)  # noqa: S603, S607
    answers = [web.ask("/readyz").status for _ in range(20)]
    check("one API container can fail unnoticed", set(answers) == {200}, answers)


def check_watch(stack: Stack) -> None:
    status = stack.compose("run", "--rm", "-T", "admin", "status")
    check("the platform reports itself well", "PROBLEM" not in status, status)
    check("it knows of the backup", "backup by our own service: 0 minutes" in status, status)
    # Rounds are 2 s here, not 60, so services that are still starting are reported at first.
    before = stack.compose("logs", "--no-color", "watch")
    started, ended = (
        before.count(f'"{e}"') for e in ("platform_problem", "platform_problem_ended")
    )
    check("nothing alarms the team without a reason", started == ended, before)

    stack.compose("stop", "worker")
    # Stands in for waiting five minutes.
    stack.compose(
        "exec", "-T", "postgres", "psql", "-U", "postgres", "autopilot", "-c",
        "UPDATE platform_marks SET marked_at = now() - interval '6 minutes' WHERE name = 'worker'",
    )  # fmt: skip
    for _ in range(20):
        log = stack.compose("logs", "--no-color", "watch").removeprefix(before)
        if '"check": "worker"' in log:
            break
        time.sleep(1)
    check("a stopped worker is noticed", '"check": "worker"' in log, log)
    stack.compose("start", "worker")


def check_secrets(stack: Stack) -> None:
    for container in stack.compose("ps", "--all", "--quiet").split():
        seen = subprocess.run(  # noqa: S603
            ["docker", "inspect", "--format", "{{json .Config.Env}} {{.Name}}", container],  # noqa: S607
            check=True, capture_output=True, encoding="utf-8",
        ).stdout  # fmt: skip
        leaked = [
            key
            for key, value in stack.values.items()
            if len(value) >= 32
            and any(n in f"{key}={value}" for n in SECRET_NAMES)
            and value in seen
        ]
        check(f"no secret in the settings of {seen.split()[-1]}", not leaked, leaked)
    ports = stack.compose("ps", "--format", "{{.Service}} {{.Publishers}}")
    open_ports = {line.split()[0] for line in ports.splitlines() if "127.0.0.1" in line}
    check("only the proxy is reachable", open_ports == {"proxy"}, ports)


def check_backup(stack: Stack, private_key: str) -> None:
    stack.compose("exec", "-T", "backup", "backup", "once")
    file = max(stack.backups.glob("*.dump.age"))
    content = file.read_bytes()
    check("the backup is encrypted", content.startswith(b"age-encryption.org/v1"))
    now = stack.compose("exec", "-T", "backup", "backup", "verify")
    refused = stack.compose("run", "--rm", "-T", "backup", "restore", file.name, check=False)
    check("a restore never overwrites a database", "Restored" not in refused, refused)

    started = time.monotonic()
    drill = ("run", "--rm", "-T", "drill")
    stack.compose(*drill, "restore", file.name, stdin=private_key)
    restored = stack.compose(*drill, "verify")
    check("the restored copy is complete and intact", restored == now, f"{now}\n{restored}")
    print(f"note: the restore took {time.monotonic() - started:.0f} s\n{restored}", end="")


def check_browser(stack: Stack) -> None:
    output = stack.compose(
        "run", "--rm", "admin", "create-organization", "--name", "Browser College",
        "--admin-email", "bea@example.com",
    )  # fmt: skip
    link = re.search(rf"{WEB}/invite#\S+", output)
    npx = shutil.which("npx")
    if link is None or npx is None:
        raise SystemExit("FAILED: the browser test needs an invitation and Node.js")
    subprocess.run(  # noqa: S603
        [npx, "playwright", "test", "production"],
        cwd=ROOT / "apps" / "web",
        env={**os.environ, "WEB_URL": WEB, "INVITE_LINK": link[0]},
        check=True,
    )


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="labpilot-", ignore_cleanup_errors=True) as folder:
        stack = Stack(Path(folder))
        # Any value will do until the image that makes the real key pair exists.
        stack.values["BACKUP_RECIPIENT"] = "none"
        stack.write()
        try:
            stack.compose("build")
            key = stack.compose(
                "run", "--rm", "--no-deps", "-T", "--entrypoint", "age-keygen", "backup"
            )
            stack.values["BACKUP_RECIPIENT"] = key.split("public key: ")[1].split()[0]
            stack.write()
            stack.compose("up", "--detach", "--wait", "--wait-timeout", "180")
            check("everything starts and is healthy", True)
            authority = stack.compose(
                "exec", "-T", "proxy", "cat", "/data/caddy/pki/authorities/local/root.crt"
            )
            web = Browser(authority)
            check_web(web)
            check_sign_in(stack, web)
            check_secrets(stack)
            check_backup(stack, key)
            check_watch(stack)
            if "--browser" in sys.argv:
                check_browser(stack)
            check_failures(stack, web)
            print("All checks passed.")
        except BaseException as error:
            if "GITHUB_ACTIONS" in os.environ:
                # Shown on the run's page, because the log needs a sign-in.
                print("::error::" + " ".join(str(error).split())[:300])
            print(stack.compose("logs", "--no-color", "--tail", "15", check=False)[-6000:])
            raise
        finally:
            if "--keep" not in sys.argv:
                # Only this throwaway project, including its invented data.
                stack.compose("--profile", "*", "down", "--volumes", check=False)


if __name__ == "__main__":
    main()
