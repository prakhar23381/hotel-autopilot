# Runbook: running a day on the website

Every command to run the program against a practice day or the final run on the Azzurro website.
Paste commands exactly as shown. There are no comments inside the code blocks, because zsh treats `#` as part of a command.
Run them from the project folder:

```bash
cd "/Users/PrakharSaxena/Documents/Code/CBIT PTE"
```

## 0. One-time setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

Put your keys in `.env`:

```
HOTEL_API_KEY=<key from the Azzurro website>
```

**Claude** reads comments, messages and the notice. You don't need an Anthropic key: if `ANTHROPIC_API_KEY`
isn't set, the program uses your Claude Pro/Max subscription through Claude Code (`claude -p`).
- That works if `claude` runs in your terminal and you are logged in. If not, run `claude` once and log in.
- Each call takes about 3–5 seconds and counts toward your plan's usage limits, roughly 30–40 calls per practice day.
- When the program starts, the log should say `Claude via your Claude Code login`.
- If Claude fails or is slow, that decision falls back to keyword rules.
- To use an API key instead, add `ANTHROPIC_API_KEY=...` to `.env`. The `llm.backend` setting in `config/settings.yaml` chooses: `auto`, `api` or `claude_cli`.

Check that the hotel key works. This only reads:

```bash
curl -s -H "Authorization: Bearer $(grep '^HOTEL_API_KEY=' .env | cut -d= -f2)" \
  https://ai-interview.azzurrohotels.com/api/hotel/v1/status
```

- `{"finished": false, "ends_at": "22:00", "hotel_time": "..."}` means the key works and a day is running.
- A 401 or 403 means the key is wrong.

Run the tests before a day:

```bash
.venv/bin/python -m pytest -q -m "not slow"
```

## 1. Practice day (about 12 real minutes)

Open two terminals in the project folder.

| When | Terminal | Command |
|---|---|---|
| Right after you press start on the website | 1 | `.venv/bin/python -m hotel run --mode practice` |
| Once it is running | 2 | `.venv/bin/python -m hotel console` |

Start the program **within a few seconds** of starting the day. Each real second is about 80 hotel seconds.

Terminal 1 shows the live dashboard. The program stops by itself when the day ends. If you'd rather have a plain
log than the dashboard, add `--plain`.

After the day, write the report:

List the run folders, newest first. The newest is the one you just ran, e.g. `practice-20261213-101500`:

```bash
ls -t runs/
.venv/bin/python -m hotel report runs/practice-20261213-101500
open runs/practice-20261213-101500/report.md
```

Each run folder has:
- `api.jsonl`: every request and answer, without the key
- `decisions.jsonl`: every decision and why it was made
- `summary.json`
- `report.md`

Copy the official score from the website into `docs/practice-log.md`.

## 2. Final run (about 60 real minutes)

Keep the Mac awake for the hour, then run the tests one last time:

```bash
caffeinate -dims &
.venv/bin/python -m pytest -q -m "not slow"
```

| When | Terminal | Command |
|---|---|---|
| Right after you start the final day | 1 | `.venv/bin/python -m hotel run --mode final` |
| Once it is running | 2 | `.venv/bin/python -m hotel console` |
| Optional: follow decisions live | 3 | `tail -f runs/$(ls -t runs \| grep ^final \| head -1)/decisions.jsonl` |

After the day:

```bash
.venv/bin/python -m hotel report runs/$(ls -t runs | grep ^final | head -1)
killall caffeinate
```

## 3. If something goes wrong

| Problem | Command |
|---|---|
| The program crashed or you closed it | `.venv/bin/python -m hotel run --mode practice --run-id <folder name>`. Use `--mode final` in the final run. It replays its saved state and never replies to a message twice. |
| Claude is slow or failing | Restart with `--run-id <folder name> --no-llm` to use keyword rules only. |
| It prints "unauthorized" and exits | The `HOTEL_API_KEY` in `.env` is wrong. |
| It runs but shows no rooms or guests | The day hasn't started on the website yet. |
| You want to see the raw API | Run `.venv/bin/python -m hotel recon`. It only reads, and saves to `runs/recon-*/`. |

## 4. Console commands (terminal 2)

Type `help` in the console for this list.

| Command | What it does |
|---|---|
| `status` | Summary of the hotel right now |
| `rooms`, `bookings [all]`, `msgs` | Tables |
| `explain <booking\|room\|msg>` | What the program knows and why it acted |
| `pause` / `resume` | Stop or restart automatic actions. Polling continues. |
| `suggest <booking>` | Best room for a booking right now |
| `assign <booking> <room>` | Give a room. Refuses to move a guest who is already staying. |
| `move <booking> <room> <reason>` | Move a staying guest. A reason is required. |
| `clean <room>`, `repair <room>` | Send staff |
| `reply <msg>` | Show the draft reply |
| `reply <msg> send` | Send the draft as it is |
| `reply <msg> text <words...>` | Send your own text. Refund promises are refused. |
| `topics <msg> a,b,c`, `escalate <msg> true\|false` | Change the draft |
| `block <rooms\|f2> [reason]`, `unblock <rooms\|f2>` | Stop or resume giving out rooms. `f2` means the whole floor 2. |
| `constraint <booking> floors=1 type=family avoid=3,4` | Extra requirements for a booking |
| `cleaners <n>`, `repairstaff <n>` | Staff available now |
| `notice` | Show notices and how far the plan has got |
| `notice run`, `notice veto` | Run the proposed plan now, or stop it. The program waits a few seconds before running a notice plan, so you have time to veto it. |
| `config <dotted.key> <value>` | Change a setting, e.g. `config rules.pre_assign_minutes 20` |
| `get <path> [k=v ...]` | Raw GET, e.g. `get /bookings page=2` |
| `post <path> <json>` | Raw POST, e.g. `post /clean {"room": 204}` |
| `stop` | End the run cleanly |

## 5. Rehearse offline with the simulator (no website needed)

Start the fake hotel in terminal 1, then start the program in terminal 2 at once, because the fake hotel's clock
starts when it does:

Terminal 1, the fake hotel at practice pace:

```bash
.venv/bin/python -m sim.simulator --speed 1.33 --seed 1
```

Terminal 2, the program:

```bash
HOTEL_API_KEY=sim .venv/bin/python -m hotel run --mode practice --base-url http://127.0.0.1:8099/api/hotel/v1
```

Terminal 3 (optional), the console:

```bash
.venv/bin/python -m hotel console
```

To see the score at any time:

```bash
curl -s localhost:8099/sim/score
```

- `--speed 1.33` matches a practice day, `--speed 0.27` the final, and `--speed 6` gives a quick run.
- `--seed` changes the scenario.
- `HOTEL_API_KEY=sim` gives the program a dummy key, so your real key isn't sent to the simulator.
- A whole simulated day as a test: `.venv/bin/python -m pytest -m slow -s`.
