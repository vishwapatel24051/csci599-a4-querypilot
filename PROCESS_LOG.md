Vishwa Patel, QueryPilot, CSCI 599 Assignment 4 (solo)

## AI tools used
I built QueryPilot with Claude Code (Claude Opus 5.5). It wrote most of the code and tests, ran the evaluations, recorded the demo, and helped draft the docs, slides and this log, which I edited. I planned the project with Claude on claude.ai. Kokoro-82M (local) voices the video. The agent runs on nemotron-3-ultra (NVIDIA NIM) and gemma4:e4b (Ollama).

## Development narrative
Getting an LLM to suggest an index is easy; trusting it is the hard part, so every fix goes through a sandbox and a human. Claude's first job was checking my plan against the spec; it caught PostgreSQL 16 planned with a parser for 18. Most later changes came from using the app myself: a blank approval dialog, a "fix" that helped only one email prefix, and a 24-minute re-run of an already tuned query. Each became a fix.

## AI-generated code attribution
Claude Opus 5.5 generated nearly all the code from my plan and bug reports: the agent (`agent/graph.py`), validator, router, memory, approvals, web UI, eval harness and deploy scripts. The stylesheet comes from my claude.ai mock-up. No external code was copied.

## Verification narrative
109 automated tests; a custom harness (13 queries × 3 repeats, all passed, median 769×); four real prompt-injection attacks over 27 runs, none causing an unapproved change; and a fix I approved myself: 108 ms to 0.75 ms on the real database.

## What I learned
Guardrails belong in code and database permissions, not prompts; a poisoned doc chunk really did get cited before I added source checks. And green tests prove little: my worst bugs appeared only when I clicked through the app.
