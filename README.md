# Hotel Operator

A program that runs a 20-room hotel by itself for a whole day through the Azzurro Hotels API. It gives arriving guests
rooms, follows booking comments, schedules the 2 cleaners and the repair person, answers guest messages and handles
the mid-day notice. A person can watch it on a live dashboard and take over at any moment from a console.

## Quick start

Set up once, then put `HOTEL_API_KEY` in `.env`. Claude needs no key: the program uses your Claude Code login
(Pro/Max) through `claude -p`, or `ANTHROPIC_API_KEY` if it is set, and otherwise keyword rules.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Start a practice day on the website, then right away run the program. It shows a live dashboard.

```bash
.venv/bin/python -m hotel run --mode practice
```

In a second terminal, open the operator console (type `help` there):

```bash
.venv/bin/python -m hotel console
```

After the day, write a timeline to `runs/<run-id>/report.md`:

```bash
.venv/bin/python -m hotel report runs/<run-id>
```

`.venv/bin/python -m hotel recon` only reads: it saves the raw API answers to `runs/recon-*/`.

**Every command for a day on the website, step by step: [docs/RUNBOOK.md](docs/RUNBOOK.md).**

Final run: `python -m hotel run --mode final`. The final mode uses slower polling and gives Claude more time, because
the hotel clock runs about 5 times slower in real time.

If the program crashes, start it again with the same `--run-id` (printed when it stops). It replays its saved events
and its action log, so it never replies to a message twice.

## Offline testing

Unit tests take seconds. A whole simulated day takes about a minute and prints the score:

```bash
.venv/bin/python -m pytest -m "not slow"
.venv/bin/python -m pytest -m slow -s
```

Rehearse against the fake hotel API on port 8099. Start it, then start the program at once in a second terminal:

```bash
.venv/bin/python -m sim.simulator --speed 4
```

```bash
HOTEL_API_KEY=sim .venv/bin/python -m hotel run --plain --base-url http://127.0.0.1:8099/api/hotel/v1
```

To see the score:

```bash
curl localhost:8099/sim/score
```

The simulator (`sim/simulator.py`) follows the brief's rules and scores a run in the same 5 categories. Its data
formats are a guess until practice confirms the real ones (see `docs/api-notes.md`).

## How it decides

| Job | How | Where |
|---|---|---|
| Room for an arriving guest | Fixed rules. Hard checks: size ≥ booked (upgrades allowed), floor 1 if step-free, comment requirements, free + clean + no cleaner inside + not blocked. Among the rooms that pass: comment wishes, exact size, and **keeping floor 1 and family rooms for the guests who will need them**. Called within about a second of `guest.arrived`. | `hotel/planners/assignment.py` |
| Booking comments | Claude turns the comment into structured requirements. Keyword rules give an answer at once, and also act as a safety net: if they see "no stairs" and Claude does not, floor 1 is still required. | `hotel/llm/services.py`, `hotel/domain/constraints.py` |
| Cleaning | Free cleaners always busy. Order: a room a waiting guest needs, rooms close to the 4-hour limit, rooms needed for arrivals soon, then the oldest. Never a room where a guest is staying: `/rooms` is checked again right before each `/clean`. | `hotel/planners/housekeeping.py` |
| Guest messages | Claude picks the topics and writes the reply. Code then enforces the rules: `escalate = refund or safety`, a keyword check adds `safety` for clear danger words, and **any reply that promises money back is replaced** by a safe text that refers the guest to the manager. If Claude is slow, keyword rules answer instead. | `hotel/llm/fallbacks.py` |
| Repairs | Something broken → repair queue. Safety first, then oldest. One repair person. | `hotel/planners/service.py` |
| Moving guests | Only for a reason: the room is unsafe, the notice requires it, or the booking changed so the room no longer suits them. Each move is logged with its reason. | `plan_relocation` |
| The notice | Claude turns the text into actions from a fixed list (block rooms or floors, move guests, change staff numbers, force cleaning or repairs, change a booking's requirements, or "manual"). The plan is shown, runs after a short window you can veto, and is tracked until it is done or the deadline passes. | `hotel/planners/notice.py` |

If Claude leaves out a step the keyword rules are sure of (for example moving guests out of rooms a notice
says must be empty), the step is added back.

Claude is used only to read text. It never calls the API directly: everything it returns is checked by code first.

## Safety nets

- **Rate limit:** at most 4 requests per second (the API allows 5). Urgent writes (a waiting guest, a safety reply) go first.
- **Old system:** GETs are retried with backoff. A POST that times out is never repeated blindly: the program checks
  `/rooms` first, or relies on the server refusing a second reply.
- **Every action is recorded** in `runs/<id>/state.db` before it is sent, with its reason. `explain <booking|room|msg>`
  in the console shows why something happened.
- **Logs:** `api.jsonl` (every request and answer), `decisions.jsonl` (every decision in plain English), `summary.json`.

## Layout

```
hotel/api        rate-limited API client         hotel/planners   assignment, cleaning, repairs, messages, notice
hotel/domain     room rules, time, comments      hotel/llm        Claude prompts, schemas, keyword fallbacks
hotel/state      world model, SQLite ledger      hotel/orchestrator.py, executor.py, console.py, dashboard.py
sim/             fake hotel for offline runs     tools/           recon and report
```
