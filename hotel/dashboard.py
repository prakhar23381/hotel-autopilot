"""Live terminal view: room grid, waiting guests, messages, notice, recent decisions."""
from __future__ import annotations

import asyncio

from rich.console import Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .domain.clock import fmt
from .journal import LEVEL_STYLE


def _room_cell(orch, r) -> Text:
    w = orch.world
    b = w.booking_in_room(r.number)
    occ = r.occupied or b is not None
    if r.blocked:
        style, label = "white on dark_red", "BLOCK"
    elif r.cleaner_inside or r.cleaning_sent_at is not None:
        style, label = "black on cyan", "clean…"
    elif occ:
        style, label = "black on green", (b.key if b else str(r.occupied_by))[:8]
    elif not r.clean:
        age = w.now() - r.dirty_since if r.dirty_since is not None else 0
        style, label = ("black on red" if age > 180 else "black on yellow"), f"dirty {age:.0f}m"
    else:
        style, label = "white on grey23", "free"
    extra = " 🔧" if r.repair_sent_at or r.broken else ""
    return Text(f"{r.number} {r.type[0].upper()} {label}{extra}".ljust(20), style=style)


def render(orch):
    w = orch.world
    now = w.now()
    grid = Table.grid(padding=(0, 1))
    for floor in (4, 3, 2, 1):
        grid.add_row(*[_room_cell(orch, w.rooms[floor * 100 + n]) for n in range(1, 6)])

    waiting = [b for b in w.bookings.values() if b.waiting]
    soon = sorted((b for b in w.bookings.values() if b.expected and b.arrival_time and b.arrival_time - now <= 120),
                  key=lambda b: b.arrival_time)
    people = Table(show_header=True, header_style="bold", box=None)
    people.add_column("guest")
    people.add_column("state")
    people.add_column("needs")
    for b in waiting:
        people.add_row(Text(b.key, style="bold red"), f"WAITING {now - b.arrived_at:.0f}m",
                       f"{b.room_type}{' step' if b.step_free else ''}")
    for b in soon[:8]:
        people.add_row(b.key, f"arr {fmt(b.arrival_time)}" + (f" → {b.room}" if b.room else ""),
                       f"{b.room_type}{' step' if b.step_free else ''}{' 💬' if b.comment else ''}")

    msgs = Table(show_header=True, header_style="bold", box=None)
    msgs.add_column("msg")
    msgs.add_column("age")
    msgs.add_column("topics")
    for m in [m for m in w.messages.values() if not m.replied][:8]:
        safety = (m.triage and "safety" in m.triage.topics) or (m.triage is None and m.urgent_hint)
        msgs.add_row(Text(m.key, style="bold red" if safety else ""), f"{now - m.received_at:.0f}m",
                     ",".join(m.triage.topics) if m.triage else "triaging…")

    top = Table.grid(expand=True)
    top.add_row(Panel(grid, title=f"Rooms  {fmt(now)}  cleaners {len(w.cleaners_busy())}/{w.cleaners}  "
                                  f"repair {len(w.repairs_busy())}/{w.repair_staff}  queue {len(w.repair_queue)}"
                                  + ("  [PAUSED]" if orch.executor.paused else "")),
                Panel(people, title="Guests"), Panel(msgs, title="Open messages"))

    parts = [top]
    for n in w.notices:
        if n.status != "done":
            left = f"{n.deadline - now:.0f} min left" if n.deadline else "no deadline found"
            parts.append(Panel(Text(f"{n.text}\nstatus: {n.status} | deadline {fmt(n.deadline)} ({left}) | "
                                    f"{orch.notices.progress()}"), title="NOTICE", style="bold red"))
    log = Text()
    for stamp, level, text in list(orch.journal.recent)[-18:]:
        log.append(f"{stamp} ", style="dim")
        log.append(text[:180] + "\n", style=LEVEL_STYLE.get(level, "white"))
    s = orch.api.stats
    parts.append(Panel(log, title=f"Decisions  |  API {s.calls} calls, {s.errors} errors, {s.rate_limited} rate-limited"
                                  f"  |  Claude {orch.llm.calls} calls, {orch.llm.failures} failed"))
    return Group(*parts)


async def run_dashboard(orch) -> None:
    with Live(render(orch), refresh_per_second=4, screen=False, transient=False) as live:
        while not orch.stop.is_set():
            await asyncio.sleep(0.5)
            live.update(render(orch))
