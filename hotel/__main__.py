"""Entry point.

  python -m hotel run --mode practice          run a hotel day (dashboard on)
  python -m hotel run --mode final --plain     final run, plain log output instead of the dashboard
  python -m hotel console                      operator console for a running program
  python -m hotel recon                        dump raw API answers (Phase 0)
  python -m hotel report runs/<id>             timeline report of a finished run
"""
from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path

from .config import ROOT, Settings


def main() -> None:
    p = argparse.ArgumentParser(prog="hotel")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--mode", choices=["practice", "final"], default="practice")
    r.add_argument("--run-id", default=None, help="reuse an id to resume after a crash")
    r.add_argument("--plain", action="store_true", help="print the log instead of the live dashboard")
    r.add_argument("--no-llm", action="store_true", help="keyword rules only")
    r.add_argument("--base-url", default=None, help="e.g. http://127.0.0.1:8099/api/hotel/v1 for the simulator")
    c = sub.add_parser("console")
    c.add_argument("--port", type=int, default=None)
    sub.add_parser("recon")
    rep = sub.add_parser("report")
    rep.add_argument("run_dir")
    args = p.parse_args()

    if args.cmd == "run":
        overrides = {"llm.enabled": False} if args.no_llm else {}
        if args.base_url:
            overrides["base_url"] = args.base_url
        cfg = Settings(args.mode, overrides=overrides)
        run_id = args.run_id or f"{args.mode}-{time.strftime('%Y%m%d-%H%M%S')}"
        from .orchestrator import Orchestrator
        orch = Orchestrator(cfg, ROOT / "runs" / run_id, dashboard=not args.plain)
        try:
            asyncio.run(orch.run())
        except KeyboardInterrupt:
            print(f"\nStopped. Resume with: python -m hotel run --mode {args.mode} --run-id {run_id}")
    elif args.cmd == "console":
        from .console import console_client
        port = args.port or Settings().get("operator.console_port", 8765)
        console_client(port)
    elif args.cmd == "recon":
        from tools.recon import main as recon
        asyncio.run(recon())
    elif args.cmd == "report":
        from tools.report import main as report
        report(Path(args.run_dir))


if __name__ == "__main__":
    main()
