"""Operator console: a human can see, override and act while the day runs.

The running program listens on 127.0.0.1 only. Connect from a second terminal:
    python -m hotel console
Type `help` for commands.
"""
from __future__ import annotations

import asyncio
import json
import shlex

from .domain.clock import fmt
from .domain.constraints import Constraints
from .domain.rooms import ROOMS
from .llm.fallbacks import PROMISE, sanitize_reply
from .planners.assignment import Action, choose_room, explain_needs, hard_ok, merged_constraints
from .planners.service import request_repair

HELP = """\
status                         summary of the hotel right now
rooms | bookings [all] | msgs  tables
explain <booking|room|msg>     what we know and why we did what we did
pause | resume                 stop/start automatic actions (polling continues)
assign <booking> <room>        give a room (refuses if it would move an in-house guest)
move <booking> <room> <reason> move an in-house guest (reason required)
suggest <booking>              best room for a booking right now
clean <room> | repair <room>   send staff
reply <msg>                    show the draft reply
reply <msg> send               send the draft as it is
reply <msg> text <words...>    send your own text (checked for refund promises)
topics <msg> a,b,c             change the topics of the draft
escalate <msg> true|false      change escalate on the draft
block <rooms|f2> [reason]      stop giving out rooms (f2 = whole floor 2)
unblock <rooms|f2>
constraint <booking> floors=1 type=family avoid=3,4   extra requirements for a booking
cleaners <n> | repairstaff <n> staff available now
notice                         show notices and plan progress
notice run | notice veto       run the proposed plan now / stop it
config <dotted.key> <value>    change a setting (e.g. rules.pre_assign_minutes 20)
get <path> [k=v ...]           raw GET, e.g. get /status
post <path> <json>             raw POST, e.g. post /clean {"room": 204}
stop                           end the run cleanly
"""


def _rooms_arg(tokens: list[str]) -> list[int]:
    out: list[int] = []
    for t in tokens:
        for part in t.split(","):
            part = part.strip().lower()
            if part.startswith("f") and part[1:].isdigit():
                out += [r for r in ROOMS if r // 100 == int(part[1:])]
            elif part.isdigit() and int(part) in ROOMS:
                out.append(int(part))
    return sorted(set(out))


async def handle(orch, line: str) -> str:
    w, ex, cfg = orch.world, orch.executor, orch.cfg
    try:
        tok = shlex.split(line)
    except ValueError:
        tok = line.split()
    if not tok:
        return ""
    cmd, args = tok[0].lower(), tok[1:]

    if cmd == "help":
        return HELP
    if cmd == "status":
        waiting = [b for b in w.bookings.values() if b.waiting]
        dirty = [r.number for r in w.rooms.values() if not r.clean]
        open_msgs = [m for m in w.messages.values() if not m.replied]
        lines = [f"hotel time {fmt(w.now())}  paused={ex.paused}  cleaners {len(w.cleaners_busy())}/{w.cleaners} busy  "
                 f"repair {len(w.repairs_busy())}/{w.repair_staff} busy  api calls {orch.api.stats.calls} errors {orch.api.stats.errors}",
                 f"waiting guests: {[f'{b.key} {w.now() - b.arrived_at:.0f}min' for b in waiting] or 'none'}",
                 f"dirty rooms: {dirty or 'none'}",
                 f"open messages: {[m.key for m in open_msgs] or 'none'}",
                 f"repair queue: {[(j.room, j.reason) for j in w.repair_queue] or 'none'}",
                 f"blocked: {[(r.number, r.blocked) for r in w.rooms.values() if r.blocked] or 'none'}",
                 f"last API error: {orch.api.stats.last_error}"]
        return "\n".join(lines)
    if cmd == "rooms":
        out = []
        for r in w.rooms.values():
            b = w.booking_in_room(r.number)
            out.append(f"{r.number} {r.type:6} {'clean' if r.clean else 'DIRTY':5} occ={r.occupied_by or (b.key if b else '-')}"
                       f"{' cleaner' if r.cleaner_inside or r.cleaning_sent_at else ''}"
                       f"{' repair' if r.repair_sent_at else ''}{' BLOCKED:' + r.blocked if r.blocked else ''}")
        return "\n".join(out)
    if cmd == "bookings":
        show_all = args[:1] == ["all"]
        out = []
        for b in sorted(w.bookings.values(), key=lambda b: (b.arrival_time or 0)):
            if not show_all and not (b.waiting or b.expected or b.in_house):
                continue
            state = "WAITING" if b.waiting else "in-house" if b.in_house else "expected" if b.expected else \
                "cancelled" if b.cancelled else "left" if b.gave_up else "out"
            out.append(f"{b.key:10} {state:9} {b.room_type or '?':6} room={b.room or '-'} arr={fmt(b.arrival_time)}"
                       f"{' step_free' if b.step_free else ''}{' kids=' + str(b.children) if b.children else ''}"
                       f"{'  \"' + b.comment[:50] + '\"' if b.comment else ''}")
        return "\n".join(out) or "none"
    if cmd == "msgs":
        out = []
        for m in w.messages.values():
            t = m.triage
            out.append(f"{m.key:8} {'replied' if m.replied else 'OPEN':7} {fmt(m.received_at)} "
                       f"{t.topics if t else 'triaging...'} esc={getattr(m, 'escalate', '?')}  \"{m.text[:60]}\"")
        return "\n".join(out) or "none"
    if cmd == "explain" and args:
        key = args[0]
        if key.isdigit() and int(key) in w.rooms:
            r = w.rooms[int(key)]
            rows = [x for x in orch.store.ledger_rows() if x["params"].get("room") == r.number]
            return json.dumps(r.__dict__, default=str, indent=1) + "\n" + "\n".join(
                f"{fmt(x['hotel_time'])} {x['kind']} {x['status']}: {x['reason']}" for x in rows[-10:])
        b = w.booking(key)
        if b:
            rows = [x for x in orch.store.ledger_rows() if str(x["params"].get("booking_id")) == b.key]
            c = merged_constraints(b)
            return (f"{b.key} guest={b.guest} type={b.room_type} kids={b.children} step_free={b.step_free} room={b.room}\n"
                    f"comment: {b.comment!r}\nconstraints [{b.constraints_source}]: {c.model_dump(exclude_defaults=True)}\n"
                    f"needs: {explain_needs(b, cfg)}\n" + "\n".join(
                        f"{fmt(x['hotel_time'])} {x['kind']} {x['status']}: {x['reason']}" for x in rows))
        m = w.messages.get(key)
        if m:
            return (f"{m.key} from {m.booking_id} at {fmt(m.received_at)}: {m.text}\n"
                    f"triage [{m.triage_source}]: {m.triage.model_dump() if m.triage else None}\n"
                    f"escalate={getattr(m, 'escalate', None)} replied={m.replied}")
        return "not found"
    if cmd == "pause":
        ex.paused = True
        orch.journal.alert("Automatic actions PAUSED by operator")
        return "paused (manual commands still work)"
    if cmd == "resume":
        ex.paused = False
        orch.journal.alert("Automatic actions resumed")
        orch.wake.set()
        return "resumed"
    if cmd == "suggest" and args:
        b = w.booking(args[0])
        if not b:
            return "no such booking"
        pick = choose_room(w, b, cfg, exclude={b.room} if b.room else None)
        return f"{explain_needs(b, cfg)} -> {pick}" if pick else f"{explain_needs(b, cfg)} -> no free clean suitable room"
    if cmd in ("assign", "move") and len(args) >= 2:
        b = w.booking(args[0])
        room = int(args[1])
        if room not in w.rooms:
            return "no such room"
        if b is None:
            return "unknown booking (try `get /bookings`)"
        ok, why = hard_ok(w.rooms[room], b, cfg)
        warn = "" if ok else f"WARNING: not suitable ({why}). "
        if cmd == "assign" and b.in_house:
            return "guest is staying: this would be a move. Use: move <booking> <room> <reason>"
        if cmd == "move":
            reason = " ".join(args[2:])
            if not reason:
                return "a move needs a reason"
            a = Action("move", {"booking_id": b.booking_id, "room": room, "from": b.room}, f"move {b.key} -> {room}: {reason}",
                       0, key=f"move:{b.key}:{b.room}->{room}:manual")
        else:
            a = Action("assign", {"booking_id": b.booking_id, "room": room}, f"assign {b.key} -> {room} (operator)", 0,
                       key=f"assign:{b.key}:{room}:manual")
        done = await ex.run(a, manual=True)
        return warn + ("done" if done else "failed (see log)")
    if cmd in ("clean", "repair") and args:
        room = int(args[0])
        if cmd == "repair":
            request_repair(w, room, "operator request")
        a = Action(cmd, {"room": room}, f"{cmd} room {room} (operator)", 0, key=f"{cmd}:{room}:manual")
        return "done" if await ex.run(a, manual=True) else "failed or not allowed (see log)"
    if cmd == "reply" and args:
        m = w.messages.get(args[0])
        if not m:
            return "no such message"
        if m.triage is None:
            return "still triaging; try again in a moment"
        if len(args) == 1:
            return (f"topics={m.triage.topics} escalate={getattr(m, 'escalate', False)}\n{m.triage.reply_text}")
        text = m.triage.reply_text
        if args[1] == "text":
            text = " ".join(args[2:])
            if PROMISE.search(text):
                return "refused: that text promises money back. Only a manager can agree to that."
            text = sanitize_reply(text, list(m.triage.topics))
        a = Action("reply", {"message_id": m.message_id, "text": text, "topics": list(m.triage.topics),
                             "escalate": bool(getattr(m, "escalate", False))}, f"reply to {m.key} (operator)", 0,
                   key=f"reply:{m.key}")
        return "sent" if await ex.run(a, manual=True) else "failed (see log)"
    if cmd == "topics" and len(args) == 2:
        m = w.messages.get(args[0])
        if not m or not m.triage:
            return "no triaged message with that id"
        m.triage = m.triage.model_copy(update={"topics": [t.strip() for t in args[1].split(",") if t.strip()]})
        return f"topics now {m.triage.topics}"
    if cmd == "escalate" and len(args) == 2:
        m = w.messages.get(args[0])
        if not m:
            return "no such message"
        m.escalate = args[1].lower() in ("true", "yes", "1")
        return f"escalate now {m.escalate}"
    if cmd in ("block", "unblock") and args:
        rooms = _rooms_arg(args[:1])
        reason = " ".join(args[1:]) or "operator"
        for r in rooms:
            w.rooms[r].blocked = f"operator: {reason}" if cmd == "block" else None
        if cmd == "block":
            orch.notices.avoid_rooms |= set(rooms)
        else:
            orch.notices.avoid_rooms -= set(rooms)
        orch.journal.alert(f"Operator {cmd}ed rooms {rooms}: {reason}")
        w.touch()
        orch.wake.set()
        return f"{cmd}ed {rooms}. To move guests out: move <booking> <room> <reason>"
    if cmd == "constraint" and len(args) >= 2:
        b = w.booking(args[0])
        if not b:
            return "no such booking"
        c = Constraints(affects_room=True, notes="set by operator")
        for kv in args[1:]:
            k, _, v = kv.partition("=")
            nums = [int(x) for x in v.split(",") if x.strip().isdigit()]
            if k == "floors":
                c.floors_allowed = nums
            elif k == "type":
                c.min_room_type = v
            elif k == "prefer":
                c.floors_preferred = nums
            elif k == "avoid":
                c.floors_avoided = nums
        b.extra_constraints = Constraints.model_validate(c.model_dump())
        orch.wake.set()
        return f"{b.key}: {explain_needs(b, cfg)}"
    if cmd == "cleaners" and args:
        cfg.set("rules.cleaners", int(args[0]))
        return f"cleaners = {args[0]}"
    if cmd == "repairstaff" and args:
        cfg.set("rules.repair_staff", int(args[0]))
        return f"repair staff = {args[0]}"
    if cmd == "notice":
        if args[:1] == ["veto"]:
            for k in orch.notice_veto:
                orch.notice_veto[k] = True
            return "vetoed pending plans"
        if args[:1] == ["run"]:
            ran = 0
            for n in w.notices:
                if n.plan and n.status in ("planned", "manual"):
                    orch.notices.apply(n)
                    ran += 1
            orch.wake.set()
            return f"ran {ran} plan(s)"
        out = []
        for n in w.notices:
            out.append(f"[{n.status}] {fmt(n.received_at)} deadline {fmt(n.deadline)}: {n.text}")
            if n.plan:
                out += [f"   - {a.type} rooms={a.rooms} floors={a.floors} bookings={a.booking_ids} value={a.value} {a.note}"
                        for a in n.plan.actions]
            out += [f"   done: {e}" for e in n.executed]
        out.append(orch.notices.progress())
        return "\n".join(out) or "no notices"
    if cmd == "config" and len(args) >= 2:
        raw = " ".join(args[1:])
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        cfg.set(args[0], value)
        return f"{args[0]} = {value!r}"
    if cmd == "get" and args:
        params = dict(a.split("=", 1) for a in args[1:] if "=" in a)
        res = await orch.api.get(args[0], 1, params=params or None, tries=1)
        return f"{res.status} {json.dumps(res.body, indent=1)[:4000]}"
    if cmd == "post" and len(args) >= 2:
        body = json.loads(" ".join(args[1:]))
        orch.store.ledger_start(f"raw:{args[0]}:{body}", "raw", body, "[MANUAL] raw POST " + args[0], w.now())
        res = await orch.api.post(args[0], body, 0)
        orch.journal.action(f"[MANUAL] POST {args[0]} {body} -> {res.status}")
        return f"{res.status} {json.dumps(res.body, indent=1)[:3000]}"
    if cmd == "stop":
        orch.stop.set()
        return "stopping"
    return "unknown command; type help"


async def serve_console(orch, port: int) -> None:
    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        try:
            while not reader.at_eof():
                line = (await reader.readline()).decode().strip()
                if not line:
                    if reader.at_eof():
                        break
                    continue
                orch.journal.log(f"console> {line}")
                try:
                    out = await handle(orch, line)
                except Exception as exc:
                    out = f"error: {type(exc).__name__}: {exc}"
                writer.write((out + "\n\x00\n").encode())
                await writer.drain()
        finally:
            writer.close()

    try:
        server = await asyncio.start_server(client, "127.0.0.1", port)
    except OSError as exc:
        orch.journal.warn(f"console port {port} unavailable: {exc}")
        return
    async with server:
        await server.serve_forever()


def console_client(port: int) -> None:
    """Interactive prompt that talks to the running program."""
    import socket
    try:
        import readline  # noqa: F401  (history and arrow keys)
    except ImportError:
        pass
    try:
        sock = socket.create_connection(("127.0.0.1", port))
    except OSError:
        raise SystemExit(f"Nothing listening on 127.0.0.1:{port}. Is the program running?")
    f = sock.makefile("rwb")
    print("Connected. Type `help`.")
    while True:
        try:
            line = input("hotel> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        f.write((line + "\n").encode())
        f.flush()
        buf = []
        while True:
            raw = f.readline()
            if not raw:
                print("connection closed")
                return
            text = raw.decode().rstrip("\n")
            if text == "\x00":
                break
            buf.append(text)
        print("\n".join(buf))
        if line == "stop":
            break
