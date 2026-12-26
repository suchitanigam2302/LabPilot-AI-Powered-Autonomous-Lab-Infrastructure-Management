"""Simulated lab computers for development and load tests. All data is invented."""

import argparse
import asyncio
import hashlib
import json
import random
import sys
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

import httpx
from autopilot_action_catalog import CATALOG
from autopilot_contracts import FINGERPRINT_HEADER

GIB = 1024**3
SCENARIOS = ("healthy", "high_cpu", "memory_full", "disk_full", "antivirus_stopped", "cloned")


def fingerprint(name: str) -> str:
    return "sha256:" + hashlib.sha256(f"simulated|{name}".encode()).hexdigest()


def sample(scenario: str, ts: datetime) -> dict[str, Any]:
    used = 0.96 if scenario == "disk_full" else 0.55
    return {
        "ts": ts.isoformat(),
        "cpu_percent": round(
            random.uniform(94, 99) if scenario == "high_cpu" else random.uniform(5, 40), 1
        ),
        "memory_percent": round(
            random.uniform(92, 95) if scenario == "memory_full" else random.uniform(35, 60), 1
        ),
        "volumes": [
            {"name": "system", "total_bytes": 256 * GIB, "free_bytes": int(256 * GIB * (1 - used))}
        ],
    }


@dataclass
class Report:
    statuses: Counter[int] = field(default_factory=Counter)
    seconds: dict[str, list[float]] = field(default_factory=dict)
    connection_errors: int = 0

    def summary(self) -> dict[str, Any]:
        def percentile(values: list[float], share: float) -> int:
            return round(1000 * sorted(values)[min(len(values) - 1, int(len(values) * share))])

        return {
            "responses": dict(self.statuses),
            "connection_errors": self.connection_errors,
            "latency_ms": {
                path: {"requests": len(v), "p50": percentile(v, 0.5), "p95": percentile(v, 0.95)}
                for path, v in self.seconds.items()
            },
        }


class SimulatedComputer:
    def __init__(
        self,
        http: httpx.AsyncClient,
        report: Report,
        name: str,
        scenario: str,
        executor: bool = False,
    ) -> None:
        self.http = http
        self.report = report
        self.name = name
        self.scenario = scenario
        self.headers = {FINGERPRINT_HEADER: fingerprint(name)}
        self.process_keys: list[str] = []
        self.executor = executor

    async def post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        started = time.perf_counter()
        response = await self.http.post(
            f"/agent/v1{path}", json={"protocol_version": 1, **body}, headers=self.headers
        )
        self.report.seconds.setdefault(path.split("/")[1], []).append(time.perf_counter() - started)
        self.report.statuses[response.status_code] += 1
        return response

    async def enroll(self, token: str) -> bool:
        response = await self.post(
            "/enroll",
            {
                "enrollment_token": token,
                "fingerprint_hash": self.headers[FINGERPRINT_HEADER],
                "hostname": self.name,
                "os_family": "windows",
                "os_version": "Windows 11 (simulated)",
                "agent_version": "0.0.0-simulated",
            },
        )
        if response.status_code == 201:
            self.headers["Authorization"] = f"Bearer {response.json()['credential']}"
        return response.status_code == 201

    async def heartbeat(self) -> None:
        body: dict[str, Any] = {"agent_version": "0.0.0-simulated"}
        if self.executor:
            body["executor"] = {
                "version": "0.0.0-simulated",
                "actions": {action.key: action.version for action in CATALOG.values()},
            }
        response = await self.post("/heartbeat", body)
        if response.status_code == 200:
            self.process_keys = response.json()["config"]["process_keys"]
            if command := response.json().get("command"):
                await self.pretend(command["command_id"])

    async def pretend(self, command_id: str) -> None:
        """Answer a command without checking it or doing anything."""
        for status in ("accepted", "succeeded"):
            await self.post(
                f"/commands/{command_id}/events",
                {
                    "status": status,
                    "occurred_at": datetime.now(UTC).isoformat(),
                    "result": {"code": "ok"},
                },
            )

    async def send(self, minutes: int = 1) -> None:
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        samples = [sample(self.scenario, now - timedelta(minutes=m)) for m in range(minutes, 0, -1)]
        await self.post("/metrics", {"samples": samples})

    async def snapshot(self) -> None:
        body: dict[str, Any] = {
            "inventory": {
                "hostname": self.name,
                "os_version": "Windows 11 (simulated)",
                "cpu_cores": 8,
                "memory_bytes": 16 * GIB,
            }
        }
        if self.process_keys:
            stopped = "antimalware_engine" if self.scenario == "antivirus_stopped" else ""
            body["system_processes"] = [
                {"process_key": key, "state": "stopped" if key == stopped else "running"}
                for key in self.process_keys
            ]
        await self.post("/snapshot", body)

    async def start(self, backfill: int) -> None:
        if backfill:
            await self.heartbeat()
            await self.send(min(backfill, 60))
            await self.snapshot()
        if self.scenario == "cloned":
            copy = SimulatedComputer(self.http, self.report, f"{self.name}-copy", "healthy")
            copy.headers = self.headers | {FINGERPRINT_HEADER: fingerprint(copy.name)}
            await copy.heartbeat()

    async def live(self, until: float) -> None:
        # Real agents wait 30 seconds. Someone who tries out maintenance should not have to.
        every = 5 if self.executor else 30
        beat = asyncio.get_running_loop().time() + random.uniform(0, every)
        upload = beat + random.uniform(0, 30)
        while (now := min(beat, upload)) < until:
            await asyncio.sleep(max(0, now - asyncio.get_running_loop().time()))
            beats = beat <= upload
            if beats:
                beat += every
            else:
                upload += 60
            try:
                await (self.heartbeat() if beats else self.send())
            except httpx.TransportError:
                # Like a real agent, carry on after a dropped connection.
                self.report.connection_errors += 1


async def simulate(args: argparse.Namespace, token: str) -> Report:
    report = Report()
    # Shorter than the server's 5 seconds, so it never closes a connection while we use it.
    limits = httpx.Limits(max_connections=100, keepalive_expiry=3)
    async with httpx.AsyncClient(base_url=args.server, limits=limits, timeout=30) as http:
        computers = [
            SimulatedComputer(
                http,
                report,
                f"{args.prefix}-{n:04}",
                args.scenario[(n - 1) % len(args.scenario)],
                args.executor,
            )
            for n in range(1, args.count + 1)
        ]
        slots = asyncio.Semaphore(20)

        async def join(computer: SimulatedComputer) -> bool:
            async with slots:
                return await computer.enroll(token)

        joined = await asyncio.gather(*(join(c) for c in computers))
        active = [c for c, ok in zip(computers, joined, strict=True) if ok]

        async def start(computer: SimulatedComputer) -> None:
            async with slots:
                await computer.start(args.backfill)

        await asyncio.gather(*(start(c) for c in active))
        if args.seconds:
            # Report normal operation, not the rush at the start.
            report.seconds.clear()
            until = asyncio.get_running_loop().time() + args.seconds
            await asyncio.gather(*(c.live(until) for c in active))
    return report


def local_server(url: str) -> str:
    if urlsplit(url).hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise argparse.ArgumentTypeError("simulated computers may only use a local server")
    return url


def main() -> int:
    parser = argparse.ArgumentParser(prog="autopilot-simulator", description=__doc__)
    parser.add_argument("--server", type=local_server, default="http://127.0.0.1:8000")
    parser.add_argument("--count", type=int, default=6)
    parser.add_argument("--seconds", type=int, default=0, help="keep running this long")
    parser.add_argument("--backfill", type=int, default=15, help="minutes of history to send first")
    parser.add_argument("--prefix", default="SIM", help="start of the computer names")
    parser.add_argument("--scenario", nargs="+", choices=SCENARIOS, default=list(SCENARIOS))
    parser.add_argument(
        "--executor",
        action="store_true",
        help="act as if the maintenance program were installed; use with --seconds",
    )
    args = parser.parse_args()
    print("Paste an enrollment token, then press Enter:", file=sys.stderr)
    report = asyncio.run(simulate(args, sys.stdin.readline().strip()))
    print(json.dumps(report.summary(), indent=2))
    return 0 if set(report.statuses) <= {200, 201, 202, 409} else 1


if __name__ == "__main__":
    sys.exit(main())
