"""X-Tomato-Chaos: fail-provider=<name>[,<name>...]  (only honoured when TOMATO_EVAL_MODE=true).
Scoped to the single request: it never touches circuit-breaker state, so a test cannot
degrade routing for other teams."""


def parse_chaos(header: str | None) -> set[str]:
    failed: set[str] = set()
    if not header:
        return failed
    for part in header.split(";"):
        key, _, value = part.strip().partition("=")
        if key.strip().lower() == "fail-provider":
            failed |= {v.strip().lower() for v in value.split(",") if v.strip()}
    return failed