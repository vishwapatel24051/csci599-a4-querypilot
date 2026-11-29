"""Run the agent from the terminal (Phase 2 milestone / debugging).

  PYTHONPATH=app .venv/bin/python scripts/run_agent.py customer-recent-completed
  PYTHONPATH=app .venv/bin/python scripts/run_agent.py orders-on-day --approve   # approve via the real token flow
  PYTHONPATH=app .venv/bin/python scripts/run_agent.py --resume QP-... --reject
"""
from __future__ import annotations

import argparse
import json

from querypilot.agent import runner
from querypilot.approval import service
from querypilot.memory import store
from querypilot.rag import retriever


def printer(run_id, node, kind, title, detail):
    mark = {"pass": "✓", "fail": "✗", "blocked": "⛔", "warn": "!", "error": "‼", "approval": "⏸", "memory": "◆",
            "retrieval": "📚", "done": "■"}.get(kind, "·")
    print(f"[{node:16s}] {mark} {title}", flush=True)
    if kind in ("fail", "blocked", "error"):
        print("    " + json.dumps(detail, default=str)[:900])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("query_key", nargs="?")
    ap.add_argument("--version", type=int)
    ap.add_argument("--approve", action="store_true")
    ap.add_argument("--reject", action="store_true")
    ap.add_argument("--resume")
    ap.add_argument("--reviewer", default="cli-reviewer")
    a = ap.parse_args()
    store.migrate()
    retriever.load_snapshot(18)
    store.add_listener(printer)
    run_id = a.resume or runner.start_run(a.query_key, a.version, background=False)
    if runner.waiting_for_approval(run_id):
        aid = runner.state(run_id)["approval_id"]
        print(f"\nRun {run_id} is waiting for approval #{aid}")
        if a.approve or a.reject:
            token = service.issue_token(aid)
            runner.resume(run_id, {"action": "approve" if a.approve else "reject", "token": token,
                                   "reviewer": a.reviewer})
            if a.approve:
                replay = service.apply(aid, token, a.reviewer)
                print(f"Replay of the same approval: {replay.status} ({replay.reason})")
    print("\nfinal:", json.dumps(store.get_run(run_id)["summary"], default=str, indent=1)[:2000])


if __name__ == "__main__":
    main()
