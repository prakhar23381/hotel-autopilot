# API notes (fill in during the first practice day)

Run `python -m hotel recon` while a practice day is running, then answer each question here.
Update `hotel/state/world.py` and `sim/simulator.py` if the real formats differ from the assumptions.

| # | Question | Assumed now | Confirmed |
|---|---|---|---|
| Q1 | Can a room be assigned before the guest arrives? Does it hold? | Unknown; `rules.pre_assign_minutes: 0` (off) | |
| Q2 | Is the room checked when the guest arrives or when we assign? | Both handled | |
| Q3 | Do children imply a bigger room? | No; `rules.children_hard_rule: false` | |
| Q4 | `/clean` with no free cleaner: refused or queued? | We never send one when both are busy | |
| Q5 | Do guests check out on their own at `checkout_due`? | Yes, via `guest.checked_out` | |
| Q6 | How does the notice give its deadline? | "by HH:MM" in the text, or a `deadline` field | |
| Q7 | In-house guests and dirty rooms at 06:00? | Read from `/rooms` and `/bookings` at start | |
| Q8 | Format of `hotel_time`, `arrival_time`, `occurred_at` | "HH:MM" or ISO; both parsed | |
| Q9 | `/events` answer shape and `next` | `{"events": [...], "next": N}` | |
| Q10 | `occupied_by`: booking_id or guest name? | Either is matched | |
| Q11 | Booking `status` values | contains cancel / checked_out / in_house / arrived | |
| Q12 | What happens when a guest leaves after waiting? Any event? | None assumed; marked "left" after 33 min | |
| Q13 | Error body when replying twice | Treated as done if it says "already" | |
| Q14 | Room numbers in POST bodies: int or string? | int | |
