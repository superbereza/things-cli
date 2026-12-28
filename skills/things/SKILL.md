---
name: things
description: Use this skill for ANY interaction with Things 3 (the macOS task manager) — it is the only supported way to read or write Things. Never reach for `osascript`/AppleScript or a raw `things:///` URL yourself; the `things` CLI wraps them correctly (and AppleScript literally cannot create or even read checklists). Trigger whenever the user mentions Things, asks "what's on today", "what's in my inbox", "what's due", "what do I need to do"; mentions tasks/todos/projects/areas/tags/deadlines/checklists; or wants to add, complete, cancel, update, search, batch-edit, or attach checklists to tasks. Also use proactively at the start of a session — run `things today` so you know what's on the user's plate. Output is JSON; pass `--pretty` for indented output while debugging, omit it when parsing.
---

# Things 3 CLI (`things`)

Reads from Things via the [`things.py`](https://github.com/thingsapi/things.py) library (direct SQLite), writes via the [Things URL scheme](https://culturedcode.com/things/help/url-scheme/) (`osascript`). Every command returns JSON on stdout.

## Running the CLI

Call `things` directly. It builds its own Python venv on first run, so there's no separate setup step.

## Cheat sheet

```bash
# Reads
things today                         # JSON array
things today --pretty                # indented
things today --grep "report" --limit 5
things projects --items              # projects + their task titles (open only by default)
things projects --items --status done   # ...including completed/canceled tasks
things areas --items                 # areas + their projects
things tags
things search "meeting" --limit 10

# General query — filter by project/area/tag/status (this is the one that reads CLOSED tasks)
things tasks --project "Work" --status done       # audit what's done in a project
things tasks --status done --limit 20             # recent logbook (completed + canceled)
things tasks --tag urgent --status incomplete     # open tasks with a tag

# Single write
things add "Buy milk" --when today --tags shopping --wait

# Batch write (JSON array OR NDJSON on stdin)
echo '[
  {"title": "T1", "notes": "n1"},
  {"title": "T2", "deadline": "2026-07-01", "list": "Work"}
]' | things add --stdin --wait

# Update / move / cancel / complete
things update UUID --list "Other Project"       # move
things update UUID --append-checklist "Item"    # add a checklist line (keeps existing + their ✓)
things update UUID --append-notes "Line"        # add to notes, keep what the user wrote
things update PROJECT_UUID --title "…" --notes "…"   # projects too: type auto-detected
things add-project "Name" --area "Home" --wait  # --wait returns the new project's uuid
things add "T" --list "P" --heading "Backlog"   # under a heading (lands at its end)
things update UUID --heading "Backlog"          # move under a heading (to its end)
things reorder --project P --heading "H" U3 U1 U2 --dry-run   # put items of H in this order
echo '{"H1":["U1","U2"],"H2":["U3"]}' | things reorder --project P --stdin   # several headings
things reorder --area "Health" P2 P1 P3          # order the projects of an area
things complete UUID1 UUID2 UUID3               # variadic
things cancel UUID                              # mark ✗ (not done)
things tag-add UUID urgent important            # ADD without replacing
things tag-remove UUID someday                  # remove subset

# Open in app
things show today
things show <uuid>

# Diagnose install
things doctor --pretty
```

## Output contract

### Reads — JSON array of items

Todos (`inbox`/`today`/`upcoming`/`anytime`/`someday`/`search`):

```json
{
  "uuid": "3aEmFg6pBm1Vihy5DofYdR",      // base62, stable; usually 22 chars, some are 21
  "title": "Buy milk",                    // may be empty string
  "type": "to-do",                        // "to-do" | "project"
  "status": "incomplete",                 // "incomplete" | "completed" | "canceled"
  "list": "Inbox",                        // "Inbox" | "Anytime" | "Someday" | ... (optional)
  "notes": "see https://...",             // optional
  "start_date": "2026-06-02",             // optional, ISO date
  "deadline": "2026-06-10",               // optional, ISO date
  "tags": ["urgent", "work"],             // optional, list of strings
  "checklist": [...],                     // optional
  "project": "Work",                      // optional, resolved name
  "project_uuid": "abc...",               // optional, paired with `project`
  "area": "Home",                         // optional, resolved name
  "area_uuid": "def..."                   // optional, paired with `area`
}
```

Projects (`projects`):
```json
{
  "uuid": "...",
  "title": "Renovate kitchen",
  "type": "project",
  "notes": "...",                         // optional
  "area": "Home",                         // optional
  "area_uuid": "...",                     // optional
  "tasks": ["Measure walls", "..."]       // only with --items
}
```

Areas (`areas`):
```json
{
  "uuid": "...",
  "title": "Home",
  "projects": ["Renovate kitchen", "..."] // only with --items
}
```

Tags (`tags`):
```json
{ "uuid": "...", "title": "urgent" }
```

### Writes — single status object (or array for batch)

```json
{ "status": "ok", "title": "Buy milk", "uuid": "..." }   // --wait fills "uuid"
{ "status": "ok", "uuid": "...", "completed": true }
{ "status": "ok", "uuid": "...", "canceled": true }
{ "status": "ok", "uuid": "...", "tags": ["a", "b"] }    // tag-add/remove
```

Errors are always:
```json
{ "status": "error", "code": "MISSING_TITLE" | "INVALID_UUID" | "NOT_FOUND" | ..., "message": "..." }
```

Exit code 1 on error.

## Cross-cutting flags

| Flag | On which | Effect |
|---|---|---|
| `--pretty`, `-p` | all | Indent JSON |
| `--grep PAT`, `-g PAT` | reads (except `search`) | Case-insensitive substring filter on title |
| `--limit N` | reads | Truncate to N items |
| `--wait` | `add` | Poll SQLite after URL fires; return real `uuid` once the todo appears (timeout ~3s) |
| `--stdin` | `add` | Read items from stdin as JSON array or NDJSON |
| `--list`/`--area` | `add`/`add-project`/`update` | Accepts **either** the project/area name OR its UUID (21–22 chars) — auto-detected (UUID skips the by-name lookup) |

## Date semantics

`--when`: `today` | `tomorrow` | `evening` | `anytime` | `someday` | `YYYY-MM-DD`
`--deadline`: `YYYY-MM-DD` (or `clear` via URL scheme, not exposed here)

- All dates are interpreted in the **local timezone** by Things.
- `today` means "today's date as Things sees it" — at 23:55 it's still today; at 00:01 it's the next day.
- `YYYY-MM-DD` works for both past and future. Setting a past date doesn't backdate the task; it just lands it where you put it.
- `--when` and `--deadline` are **different**: `when` is "I plan to start on this date" (drives the Today/Upcoming lists), `deadline` is "must be done by" (shows a red flag near the date).

## Reading closed tasks — `tasks` (the general filter)

The list commands (`today`/`inbox`/`upcoming`/…) and `projects --items` show **only
open** todos by default — they're views of "what's actionable". To read **completed
or canceled** tasks (audit "what got done", logbook, etc.), use `tasks`, the general
query that exposes the underlying filter:

```bash
things tasks --project <name|uuid> --status done     # everything closed in a project
things tasks --status completed --limit 50           # the logbook
things tasks --area Home --status all                # any status in an area
```

| Flag | Meaning |
|---|---|
| `--project <name\|uuid>` | scope to a project (name auto-resolved to UUID) |
| `--area <name\|uuid>` | scope to an area |
| `--tag <tag>` | scope to a tag |
| `--status` | `incomplete` (default) · `completed` · `canceled` · `done` (= completed+canceled) · `all` |

Same `--grep` / `--limit` / `--pretty` as the other reads. `projects --items` also
takes `--status` to control which task titles it lists per project.

> Without scope (`--project`/`--area`/`--tag`), `--status completed`/`done`/`all`
> returns your **entire** logbook — pass `--limit`.

## Common workflows

### Capture multiple items quickly

```bash
echo '[
  {"title": "Email Alice",        "when": "today", "tags": "comms"},
  {"title": "Review PR #1234",    "when": "today"},
  {"title": "Pay credit card",    "deadline": "2026-06-15", "list": "Personal"}
]' | things add --stdin --wait --pretty
```

Returns an array of `{status, title, uuid}`. Each item is a separate URL-scheme call; Things may briefly take focus on the first one.

### Complete several at once

```bash
things complete UUID1 UUID2 UUID3
```

If you have them in a variable from a previous query, **don't quote** the expansion:

```bash
uuids=$(things search "milk" | jq -r '.[].uuid')
things complete $uuids           # correct
things complete "$uuids"         # WRONG: argparse sees one space-separated string,
                                 # the validator will reject it with INVALID_UUID
```

### Move a task between projects

```bash
# By name (case-sensitive, must match exactly)
things update <uuid> --list "Other Project"

# By UUID (unambiguous)
things update <uuid> --list MDs59magzJkPhhpPSnZSq
```

If the name matches both a project and an area, projects win.

### Add a tag without losing existing ones

```bash
things tag-add <uuid> urgent reviewed     # adds 'urgent' and 'reviewed'
things tag-remove <uuid> draft            # removes 'draft' only
things update <uuid> --tags "x,y"         # REPLACES all tags (advanced)
```

### `--checklist` for `add`

> **Checklists go through THIS CLI — never AppleScript/`osascript`.** Things' AppleScript
> dictionary has no `checklist items` element: you can't *create or even read* them that way
> (`osascript` errors with "found plural class name"). The raw `things:///add?…&checklist-items=`
> URL works but is fiddly to encode — these flags wrap it correctly. Add to a specific project
> with `--list "Project Name"`.

Repeat the flag for multiple lines:

```bash
things add "Trip prep" \
    --checklist "Pack toothbrush" \
    --checklist "Charge headphones" \
    --checklist "Confirm taxi"
```

The values become bullet items inside the new todo.

### Edit the checklist of an *existing* todo (`update`)

`update` can also touch a todo's checklist. Repeat the flag for multiple items:

```bash
things update <uuid> --append-checklist "New item"     # add to the end, leave existing items + their ✓ untouched
things update <uuid> --prepend-checklist "First item"  # add to the start
things update <uuid> --checklist "Only" --checklist "These"   # REPLACE the whole checklist
```

- **`--append-checklist` / `--prepend-checklist`** are the safe ones: existing items
  and their completion state are preserved — use these to "fill in what's missing".
- **`--checklist`** REPLACES the entire checklist. That **drops the completion state**
  of existing items (the URL scheme can't re-check individual items), so reach for it
  only when you really want a clean slate.

### Verify a write actually landed

Use `--wait`:

```bash
result=$(things add "Buy milk" --wait)
uuid=$(echo "$result" | jq -r .uuid)
[ -n "$uuid" ] && echo "ok: $uuid" || echo "the write didn't show up in SQLite within 3s"
```

If `--wait` times out the response is `{"status":"pending","title":"...","message":"..."}` rather than `ok` — the URL fired but Things didn't materialize the row in time. Usually Things is just slow or paused — **or two Things instances are running** (see the single-instance rule below).

## Projects vs to-dos (and the error dialog)

The URL scheme has two different commands: `update` (to-dos) and `update-project`
(projects). Sending a project's id to `update` (or any unknown id) makes Things show a
**modal dialog on the user's screen** — "Cannot update to-do with ID … because it does
not exist" — while the CLI used to print `ok`. Since 1.5.0 the CLI reads the id from
SQLite first:

- `update`, `complete`, `cancel` pick `update` or `update-project` by the item's type;
- an unknown id → `NOT_FOUND` error, **nothing is sent** (no dialog);
- checklist flags on a project → `UNSUPPORTED_FOR_PROJECT` (projects have no checklist);
- `update <project> --list X` moves the project to **area** X (a project cannot go
  inside another project).

Still true of the app itself:

- **Prefer `--append-notes` over `--notes`** when the item already has the user's
  notes: `--notes` replaces them.
- **Repeating to-dos** (the template of a repeat) can't be completed or canceled
  through the URL scheme — the user does it in the app.
- **No delete**: `cancel` (✗) is the closest. Say so when the user asks to "delete".
- If a write still pops a dialog, ask the user to press OK and tell them what caused
  it; a dialog left open blocks the next URL-scheme writes.

## Headings and order inside a project (moving items up/down)

Users split projects into headings and care about **order** — e.g. a goal line with
its `↳` sub-lines right under it. **There is no way to put an item at a position**
("before X", "after Y", "move up"):

- URL scheme: no position parameter at all.
- AppleScript: `move to do id A to before to do id B` → error -1700
  ("Can't make before to do … into type list"). `move` takes only a list.
- New items: `add --list P` with no `--heading` lands **above all headings** (top of
  the project), not next to related items. That is how a structure "breaks".

The only lever: **`--heading H` always puts the item at the END of heading H**
(`add --heading H`, or `update <uuid> --heading H`; an item already under H doesn't
move — send it to another heading first).

### Reading a project with headings: don't mistake a heading for an empty to-do

Headings are easy to misread, and it has happened: an agent proposed to "cancel an
empty to-do" that was really a heading holding the user's whole 9-item roadmap.

- `things projects --items` **does not show headings**. `tasks` is a flat list of
  titles, and you can't tell which heading an item sits under.
- In raw SQLite (`TMTask`), a heading is a row with **`type = 2`** (0 = to-do,
  1 = project). Its notes are empty and it has no checklist, so it *looks* like an
  empty to-do. A to-do under a heading has **`project = NULL` and `heading = <heading
  uuid>`**. That means `WHERE project = '<P>'` returns the heading and loose to-dos
  but **silently drops everything under headings**.
- Correct query, with heading rows marked and children included:
  ```sql
  SELECT t.type, t.status, t.title, h.title AS heading
  FROM TMTask t LEFT JOIN TMTask h ON t.heading = h.uuid
  WHERE (t.project = '<P>' OR h.project = '<P>') AND t.trashed = 0
  ORDER BY t."index";
  ```
- Before calling anything "empty", a "duplicate" or "leftover", check its `type`
  and look for rows with `heading = <its uuid>`. Never cancel or rename a heading on
  that basis, and remember the user sees it as a section title, not a task.

### `things reorder` — put items in the order you want (use this, not a hand recipe)

```bash
# to-dos under headings: plan = {heading title: [uuid, ...]} in screen order
echo '{"Heading A": ["U1","U2","U3"], "Heading B": ["U4"]}' \
  | things reorder --project <P> --stdin --dry-run    # look at the moves first
echo '…same…' | things reorder --project <P> --stdin  # then do it
things reorder --project <P> --heading "Heading A" U1 U2 U3   # one heading, no JSON

# projects of an area, top to bottom
things reorder --area "Backlog Health" P1 P2 P3 [--via-area "Someday"] [--dry-run]
```

- **List every open item of each heading you name** (an item may come from another
  heading: that's a move). An unlisted item would end up above the reordered block, so
  the command refuses with `UNLISTED_ITEMS` and names them. Same for an area.
- It moves only what's out of place: items already at the top (to-dos) or bottom
  (projects) in the right order stay put.
- How it works (the Things facts behind it): `--heading H` puts a to-do at the end of H
  and is a no-op if it's already under H, so such an item is bounced to the project top
  first. A project moved into an area lands at the **top**, and moving it into its own
  area is a no-op, so projects are bounced through `--via-area` (default: the first
  other area; it sits there under a second) in **reverse** order.
- After writing it re-reads the order from SQLite (`"index"`) and returns `ok`, or
  `mismatch` with the real order and exit 1. Still tell the user what you changed.
- It reorders the user's own lines: do it with their ok (show the target order first).

### Avoiding it

- Always pass `--heading` when adding into a project that has headings.
- Add a block (parent, then its `↳` children) **in final order, one by one, to the
  end of the target heading** — then it is contiguous with no reshuffling.

## Tips for the agent

- **Run `things today` once at session start** — it gives you context on what the user is juggling, lets you offer relevant help unprompted, and the UUIDs you see can be reused for `complete`/`update`/`cancel` without re-querying.
- **Use `--wait` for any add the user might immediately want to manipulate** (e.g. they say "add Buy milk and tag it urgent" → `things add ... --wait`, then `things tag-add <returned uuid> urgent`).
- **Batch through `--stdin`** when adding more than 2 items — N URL-scheme calls is N pops of Things' menubar; batching keeps it to one stream.
- **`things doctor`** if anything write-related fails: it checks Things 3 is reachable, the auth token is available (needed for `complete`/`update`/`cancel`/`tag-*`), the SQLite read path works, and that **only one Things instance is running** (a duplicate stalls Things Cloud sync).
- **Don't quote `$uuids`** when forwarding from a query (`things complete $uuids`) — the validator will reject space-joined strings with a clear hint.
- **No `trash` command** — Things' URL scheme can't delete; use `cancel` to mark "won't do" (✗) or `complete` to mark done (✓). Real deletion is GUI-only.

## Only one Things instance

**Never run two copies of the Things app at once.** Only one instance owns the
Things Cloud sync connection; a second instance can grab that connection and then go
stale, so the app looks open and writable but **silently stops syncing to Things
Cloud** (other devices never receive the changes, and changes from them never arrive).
Local writes still land in the SQLite DB, which masks the problem.

- Symptom: writes succeed / `--wait` returns `ok`, the task is in the local DB and in
  the app, but it **never reaches the phone/other devices** (and vice-versa).
- Check: `pgrep -x Things3` — if it returns **more than one PID**, that's the bug.
- Fix: quit the duplicate (keep one), or quit Things entirely and reopen a single
  instance, then it resyncs. This is a *sync* problem, not a CLI problem — the CLI
  read/write path keeps working either way.

## Limitations

- Writes are fire-and-forget through the URL scheme — without `--wait` you can't tell if Things accepted them.
- Tag mutations via the URL scheme always pass a full list; `tag-add` and `tag-remove` read the current tags via `things.py` first, then send the new full set.
- `--grep` filters in Python after fetching everything — no SQL-side pushdown. Fine for typical Things-sized lists (hundreds of items), not for huge personal databases.
- `search` accepts only one query string; for compound queries pipe to `jq`.
