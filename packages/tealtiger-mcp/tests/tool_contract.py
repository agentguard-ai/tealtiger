"""Tool names shared by the in-process tests and the installed stdio check."""

import json
import sys
from collections import Counter
from pathlib import Path

EXPECTED_TOOLS = {
    "check_budget",
    "check_pii",
    "check_injection",
    "check_content",
    "detect_secrets",
    "evaluate_action",
    "evaluate_guardrails",
    "estimate_cost",
    "compare_costs",
    "list_supported_models",
    "policy_status",
    "redact_pii",
    "redact_secrets",
    "security_preflight",
}


def check_stdio(report):
    """Compare every tools/list page in a successful mcp-statecheck capture."""
    if report["generation"]["outcome"] != "passed":
        raise SystemExit("The stdio check did not pass")

    names = Counter(
        tool["name"]
        for event in report["normalized_events"]
        if event["kind"] == "response" and event["target_action_id"].startswith("tools-list")
        for tool in event["payload"]["tools"]
    )
    expected = Counter(EXPECTED_TOOLS)
    if names != expected:
        raise SystemExit(
            f"stdio tools/list mismatch: missing {sorted((expected - names).elements())}, "
            f"unexpected {sorted((names - expected).elements())}"
        )
    print(f"Verified all {len(names)} tools over stdio")


if __name__ == "__main__":
    check_stdio(json.loads(Path(sys.argv[1]).read_bytes()))
