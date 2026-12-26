"""A stand-in for the AI provider in development and tests. Sends nothing.

It follows fixed rules, but reads real tool results through the same MCP server
and egress gate. The web app labels its reports as tests.
"""

import json
from typing import Any, Literal

from autopilot_server.worker.egress import Reply

NOTICE = "Written by a test model with fixed rules, not by an AI."
ROUNDS = (
    ("get_diagnostic_report", "get_computer"),
    ("compare_with_lab", "list_alerts", "list_action_history", "list_available_actions"),
)


def _results(steps: list[dict[str, Any]]) -> dict[str, tuple[str, Any]]:
    """Tool results in the conversation: tool name, then evidence ID and data."""
    found = {}
    for step in steps:
        if step["type"] == "function_result" and not step["is_error"]:
            content = json.loads(step["result"][0]["text"])
            found[step["name"]] = (content["evidence_id"], content["data"])
    return found


class FakeModel:
    name: Literal["gemini", "fake"] = "fake"
    model = "test-rules-1"

    async def create(self, payload: dict[str, Any]) -> Reply:
        steps = payload["input"]
        if "response_format" in payload:
            return self._say(json.dumps(self._report(steps)))
        asked = [step["name"] for step in steps if step["type"] == "function_call"]
        for tools in ROUNDS:
            if tools[0] not in asked:
                return self._call(len(asked), {tool: {} for tool in tools})
        if "propose_maintenance_action" not in asked and self._may_clean(_results(steps)):
            reason = "A drive is nearly full, and clearing old temporary files has a low risk."
            action = {
                "action_key": "clear_temp_files",
                "reason": reason,
                "params": {"min_age_days": 30},
            }
            return self._call(len(asked), {"propose_maintenance_action": action})
        return self._say("I have enough evidence.")

    def _call(self, start: int, calls: dict[str, dict[str, Any]]) -> Reply:
        steps = [
            {"type": "function_call", "id": f"call-{start + n}", "name": name, "arguments": args}
            for n, (name, args) in enumerate(calls.items())
        ]
        return Reply(steps, "", model=self.model)

    def _say(self, words: str) -> Reply:
        step = {"type": "model_output", "content": [{"type": "text", "text": words}]}
        return Reply([step], words, model=self.model)

    @staticmethod
    def _may_clean(results: dict[str, tuple[str, Any]]) -> bool:
        _, report = results.get("get_diagnostic_report", ("", {}))
        _, actions = results.get("list_available_actions", ("", {}))
        full = any(f["kind"] == "disk_full" for f in report.get("open_findings", []))
        return full and any(a["action_key"] == "clear_temp_files" for a in actions["actions"])

    @staticmethod
    def _report(steps: list[dict[str, Any]]) -> dict[str, Any]:
        results = _results(steps)
        evidence_id, report = results.get("get_diagnostic_report", ("", None))
        if report is None:
            return {
                "summary": "The diagnostic report could not be read.",
                "evidence": [],
                "probable_causes": [],
                "recommendations": ["Check whether the computer is reporting."],
                "limitations": [NOTICE],
            }
        findings = report["open_findings"][:5]
        return {
            "summary": " ".join([report["summary"], *(f["title"] + "." for f in findings)]),
            "evidence": [
                {
                    "id": evidence_id,
                    "finding": "; ".join(f["title"] for f in findings) or report["summary"],
                }
            ],
            "probable_causes": [
                {
                    "cause": finding["explanation"],
                    "confidence": "medium",
                    "evidence_ids": [evidence_id],
                }
                for finding in findings
            ],
            "recommendations": [s for f in findings for s in f["steps"]][:6],
            "limitations": [NOTICE, *report["limitations"]][:6],
        }
