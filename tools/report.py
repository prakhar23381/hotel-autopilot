"""Turn a run folder into report.md: a timeline plus checks against the hotel's rules."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path


def main(run_dir: Path) -> None:
    decisions = [json.loads(l) for l in (run_dir / "decisions.jsonl").read_text().splitlines() if l.strip()]
    api = [json.loads(l) for l in (run_dir / "api.jsonl").read_text().splitlines() if l.strip()] \
        if (run_dir / "api.jsonl").exists() else []
    summary = json.loads((run_dir / "summary.json").read_text()) if (run_dir / "summary.json").exists() else {}
    lines = [f"# Run report: {run_dir.name}", ""]
    if summary:
        lines += ["## Summary", "```", json.dumps(summary, indent=2), "```", ""]
    calls = Counter(f"{a['method']} {a['path']}" for a in api)
    errors = Counter(f"{a['method']} {a['path']} -> {a['status']}" for a in api if not a.get("ok"))
    lines += ["## API", "| call | count |", "|---|---|"] + [f"| {k} | {v} |" for k, v in calls.most_common()]
    if errors:
        lines += ["", "Errors:", ""] + [f"- {k}: {v}" for k, v in errors.most_common()]
    alerts = [d for d in decisions if d["level"] == "alert"]
    lines += ["", "## Alerts", ""] + [f"- `{d['hotel_time']}` {d['text']}" for d in alerts]
    lines += ["", "## Actions", ""] + [f"- `{d['hotel_time']}` {d['text']}" for d in decisions if d["level"] == "action"]
    lines += ["", "## Full timeline", ""] + [f"- `{d['hotel_time']}` [{d['level']}] {d['text']}" for d in decisions]
    (run_dir / "report.md").write_text("\n".join(lines))
    print(f"Wrote {run_dir / 'report.md'}  ({len(decisions)} decisions, {len(api)} API calls, {len(alerts)} alerts)")
