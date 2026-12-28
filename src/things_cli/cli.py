#!/usr/bin/env python3
"""Things 3 CLI — based on things-mcp by hald.

Read operations use the things.py library (direct SQLite).
Write operations use the Things URL scheme via osascript.
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
from typing import Any, Dict, Iterable, List, Optional

__version__ = "1.7.0"

# ---------------------------------------------------------------------------
# things.py — optional dependency for reads & for fetching the auth token.
# ---------------------------------------------------------------------------
try:
    import things
    HAS_THINGS_LIB = True
except ImportError:
    HAS_THINGS_LIB = False


# Things 3 stores UUIDs as base62 strings, usually 22 chars (e.g. "3aEmFg6pBm1Vihy5DofYdR")
# but some are 21 (a leading zero digit dropped), e.g. "h1r4crLA8fBNFMR9aZrti".
UUID_RE = re.compile(r"^[A-Za-z0-9]{21,22}$")


def is_uuid(s: Optional[str]) -> bool:
    return bool(s and UUID_RE.match(s))


def die(msg: str, code: str = "error") -> None:
    """Print structured error to stdout, exit 1."""
    print(json.dumps({"status": "error", "code": code, "message": msg},
                     ensure_ascii=False))
    sys.exit(1)


def print_json(payload: Any, pretty: bool = False) -> None:
    print(json.dumps(payload, ensure_ascii=False,
                     indent=2 if pretty else None))


# ============================================================================
# URL Scheme (write operations)
# ============================================================================

def execute_url(url: str) -> None:
    """Open a things:// URL via osascript (no app focus stealing)."""
    try:
        subprocess.run(
            ["osascript", "-e", f'tell application "Things3" to open location "{url}"'],
            check=True, capture_output=True, text=True,
        )
    except subprocess.CalledProcessError:
        import webbrowser
        webbrowser.open(url)


def construct_url(command: str, params: Dict[str, Any]) -> str:
    """Build a things:// URL from command + params."""
    url = f"things:///{command}"

    # Auto-attach auth token for update operations
    if command in ("update", "update-project") and HAS_THINGS_LIB:
        token = things.token()
        if token:
            params = {**params, "auth-token": token}

    encoded = []
    for k, v in params.items():
        if v is None:
            continue
        if isinstance(v, bool):
            v = str(v).lower()
        elif isinstance(v, list):
            v = ",".join(str(x) for x in v)
        encoded.append(f"{k}={urllib.parse.quote(str(v))}")
    if encoded:
        url += "?" + "&".join(encoded)
    return url


def _split_list_param(params: Dict[str, Any], key: str = "list") -> None:
    """In-place: convert {key: 'value'} to {key-id: uuid} if value looks like a UUID."""
    val = params.get(key)
    if val is None:
        return
    if is_uuid(val):
        params.pop(key)
        params[f"{key}-id"] = val


# ============================================================================
# Verification helper (--wait)
# ============================================================================

def poll_for_new_uuid(
    title: str,
    before_uuids: Iterable[str],
    timeout_s: float = 3.0,
    interval_s: float = 0.2,
) -> Optional[str]:
    """Wait until a todo with matching title and a NEW uuid appears."""
    if not HAS_THINGS_LIB:
        return None
    before = set(before_uuids)
    target = (title or "").strip()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for t in (things.search(target) or []):
            if t["uuid"] in before:
                continue
            if (t.get("title") or "").strip() == target:
                return t["uuid"]
        time.sleep(interval_s)
    return None


def snapshot_uuids_for_title(title: str) -> List[str]:
    """Capture uuids of existing todos matching title (for --wait delta)."""
    if not HAS_THINGS_LIB:
        return []
    target = (title or "").strip()
    return [t["uuid"] for t in (things.search(target) or [])
            if (t.get("title") or "").strip() == target]


# ============================================================================
# Formatters (read output)
# ============================================================================

def format_todo(todo: dict) -> dict:
    result = {
        "uuid": todo.get("uuid"),
        "title": todo.get("title"),
        "type": todo.get("type"),
        "status": todo.get("status"),
    }
    for src, dst in (("notes", "notes"), ("start", "list"),
                     ("start_date", "start_date"), ("deadline", "deadline"),
                     ("tags", "tags"), ("checklist", "checklist")):
        v = todo.get(src)
        if v:
            result[dst] = v
    # Resolve project/area names
    if todo.get("project") and HAS_THINGS_LIB:
        try:
            proj = things.get(todo["project"])
            if proj:
                result["project"] = proj["title"]
                result["project_uuid"] = todo["project"]
        except Exception:
            pass
    if todo.get("area") and HAS_THINGS_LIB:
        try:
            ar = things.get(todo["area"])
            if ar:
                result["area"] = ar["title"]
                result["area_uuid"] = todo["area"]
        except Exception:
            pass
    return result


def format_project(project: dict, include_items: bool = False,
                   status: str = "incomplete") -> dict:
    result = {
        "uuid": project.get("uuid"),
        "title": project.get("title"),
        "type": "project",
    }
    if project.get("notes"):
        result["notes"] = project["notes"]
    if project.get("area") and HAS_THINGS_LIB:
        try:
            ar = things.get(project["area"])
            if ar:
                result["area"] = ar["title"]
                result["area_uuid"] = project["area"]
        except Exception:
            pass
    if include_items and HAS_THINGS_LIB:
        todos = query_todos(status, project=project["uuid"])
        result["tasks"] = [t["title"] for t in todos]
    return result


def apply_read_filters(items: list, args: argparse.Namespace,
                        field: str = "title") -> list:
    """Apply --grep / --limit common to read commands."""
    grep = getattr(args, "grep", None)
    if grep:
        gp = grep.lower()
        items = [it for it in items if gp in ((it.get(field) or "").lower())]
    limit = getattr(args, "limit", None)
    if limit and limit > 0:
        items = items[:limit]
    return items


STATUS_CHOICES = ("incomplete", "completed", "canceled", "done", "all")


def query_todos(status: str = "incomplete", **kwargs) -> list:
    """things.todos with our extended status vocab.

    done = completed + canceled (everything you've finished/dropped);
    all  = any status. Otherwise passes through to things.py.
    """
    if not HAS_THINGS_LIB:
        return []
    if status == "all":
        return things.todos(status=None, **kwargs) or []
    if status == "done":
        return ((things.todos(status="completed", **kwargs) or [])
                + (things.todos(status="canceled", **kwargs) or []))
    return things.todos(status=status, **kwargs) or []


def resolve_scope(value: Optional[str], kind: str) -> Optional[str]:
    """Resolve a project/area given by NAME or UUID to its UUID (passthrough if UUID)."""
    if value is None or is_uuid(value):
        return value
    if not HAS_THINGS_LIB:
        return value
    pool = things.projects() if kind == "project" else things.areas()
    for p in (pool or []):
        if (p.get("title") or "") == value:
            return p["uuid"]
    die(f"{kind} not found by name: {value!r}", code="NOT_FOUND")
    return None


# ============================================================================
# Read commands
# ============================================================================

def _require_lib() -> None:
    if not HAS_THINGS_LIB:
        die("things.py library not installed — run install.sh to set up venv",
            code="MISSING_LIB")


def cmd_inbox(args):
    _require_lib()
    out = [format_todo(t) for t in (things.inbox(include_items=True) or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_today(args):
    _require_lib()
    out = [format_todo(t) for t in (things.today(include_items=True) or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_upcoming(args):
    _require_lib()
    out = [format_todo(t) for t in (things.upcoming(include_items=True) or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_anytime(args):
    _require_lib()
    out = [format_todo(t) for t in (things.anytime(include_items=True) or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_someday(args):
    _require_lib()
    out = [format_todo(t) for t in (things.someday(include_items=True) or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_projects(args):
    _require_lib()
    status = getattr(args, "status", "incomplete")
    out = [format_project(p, args.items, status) for p in (things.projects() or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_tasks(args):
    """General todo query: filter by project / area / tag / status."""
    _require_lib()
    kwargs = {}
    proj = resolve_scope(getattr(args, "project", None), "project")
    area = resolve_scope(getattr(args, "area", None), "area")
    if proj:
        kwargs["project"] = proj
    if area:
        kwargs["area"] = area
    if getattr(args, "tag", None):
        kwargs["tag"] = args.tag
    out = [format_todo(t) for t in query_todos(args.status, **kwargs)]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_areas(args):
    _require_lib()
    out = []
    for area in (things.areas() or []):
        a = {"uuid": area["uuid"], "title": area["title"]}
        if args.items:
            projects = things.projects(area=area["uuid"]) or []
            a["projects"] = [p["title"] for p in projects]
        out.append(a)
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_tags(args):
    _require_lib()
    out = [{"uuid": t["uuid"], "title": t["title"]}
           for t in (things.tags() or [])]
    print_json(apply_read_filters(out, args), args.pretty)


def cmd_search(args):
    _require_lib()
    out = [format_todo(t)
           for t in (things.search(args.query, include_items=True) or [])]
    # apply --limit only (grep doesn't compose with explicit search query)
    limit = getattr(args, "limit", None)
    if limit and limit > 0:
        out = out[:limit]
    print_json(out, args.pretty)


# ============================================================================
# Write commands
# ============================================================================

def _todo_params(item: dict) -> Dict[str, Any]:
    """Map our normalized todo dict to Things URL scheme params."""
    params: Dict[str, Any] = {"title": item.get("title")}
    for src, dst in (("notes", "notes"), ("when", "when"),
                     ("deadline", "deadline"), ("tags", "tags"),
                     ("list", "list"), ("heading", "heading")):
        if item.get(src):
            params[dst] = item[src]
    if item.get("checklist"):
        params["checklist-items"] = "\n".join(item["checklist"])
    _split_list_param(params, "list")
    return params


def _parse_stdin_items(raw: str) -> List[dict]:
    """Parse stdin as JSON array OR NDJSON (one JSON object per line)."""
    raw = raw.strip()
    if not raw:
        return []
    if raw.startswith("["):
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise ValueError("expected a JSON array")
        return parsed
    items = []
    for ln in raw.split("\n"):
        ln = ln.strip()
        if not ln:
            continue
        items.append(json.loads(ln))
    return items


def _add_one(item: dict, wait: bool) -> Dict[str, Any]:
    title = item.get("title")
    if not title:
        return {"status": "error", "code": "MISSING_TITLE",
                "message": "item has no title", "item": item}
    before = snapshot_uuids_for_title(title) if wait else []
    execute_url(construct_url("add", _todo_params(item)))
    out: Dict[str, Any] = {"status": "ok", "title": title}
    if wait:
        uuid = poll_for_new_uuid(title, before)
        if uuid:
            out["uuid"] = uuid
        else:
            out["status"] = "pending"
            out["message"] = "URL fired but new todo didn't appear within timeout"
    return out


def cmd_add(args):
    if args.stdin:
        try:
            items = _parse_stdin_items(sys.stdin.read())
        except (json.JSONDecodeError, ValueError) as e:
            die(f"failed to parse stdin: {e}", code="BAD_INPUT")
        if not items:
            die("stdin had no items", code="EMPTY_INPUT")
        results = [_add_one(it, args.wait) for it in items]
        print_json(results, args.pretty)
        return

    if not args.title:
        die("title is required (or pass --stdin for batch)", code="MISSING_TITLE")

    item = {
        "title": args.title,
        "notes": args.notes,
        "when": args.when,
        "deadline": args.deadline,
        "tags": args.tags,
        "list": args.list,
        "checklist": args.checklist,
        "heading": args.heading,
    }
    print_json(_add_one(item, args.wait), args.pretty)


def cmd_add_project(args):
    params: Dict[str, Any] = {"title": args.title}
    for src in ("notes", "when", "deadline", "tags", "area"):
        v = getattr(args, src, None)
        if v:
            params[src] = v
    if args.todos:
        params["to-dos"] = "\n".join(args.todos)
    _split_list_param(params, "area")
    before = set()
    if args.wait and HAS_THINGS_LIB:
        before = {p["uuid"] for p in (things.projects() or [])}
    execute_url(construct_url("add-project", params))
    out = {"status": "ok", "title": args.title}
    if args.wait:
        uuid = None
        if HAS_THINGS_LIB:
            end = time.monotonic() + 3.0
            while time.monotonic() < end and not uuid:
                uuid = next((p["uuid"] for p in (things.projects() or [])
                             if p["uuid"] not in before
                             and (p.get("title") or "").strip() == args.title.strip()), None)
                if not uuid:
                    time.sleep(0.2)
        if uuid:
            out["uuid"] = uuid
        else:
            out["status"] = "pending"
            out["message"] = "URL fired but new project didn't appear within timeout"
    print_json(out, args.pretty)


def _kind_of(uuid: str) -> Optional[str]:
    """'to-do' | 'project' | None (not found). Read from SQLite BEFORE firing a URL:
    the URL scheme has separate update / update-project commands, and a wrong or
    unknown id makes Things show a modal error dialog on the user's screen
    ("Cannot update to-do with ID … because it does not exist")."""
    try:
        item = things.get(uuid)
    except Exception:
        item = None
    if not item:
        return None
    t = item.get("type")
    return t if t in ("to-do", "project") else t


def _update_command(uuid: str) -> str:
    kind = _kind_of(uuid)
    if kind is None:
        die(f"no to-do or project with id {uuid} (nothing sent to Things)", code="NOT_FOUND")
    if kind == "project":
        return "update-project"
    if kind != "to-do":
        die(f"id {uuid} is a {kind}, not a to-do or project", code="UNSUPPORTED_TYPE")
    return "update"


def _validate_uuids(uuids: List[str]) -> None:
    """Fail fast on malformed UUIDs (incl. accidental space-joined args)."""
    for u in uuids:
        if not is_uuid(u):
            preview = u if len(u) < 80 else u[:77] + "..."
            die(f'invalid Things UUID: "{preview}" — '
                f'expected a 21–22-char alphanumeric string. '
                f'If passing multiple UUIDs from a shell variable, do not quote: '
                f'`things complete $uuids`, not `things complete "$uuids"`.',
                code="INVALID_UUID")


def cmd_complete(args):
    _require_lib()  # for auth token
    _validate_uuids(args.uuid)
    cmds = {u: _update_command(u) for u in args.uuid}
    results = []
    for uuid in args.uuid:
        execute_url(construct_url(cmds[uuid], {"id": uuid, "completed": True}))
        results.append({"status": "ok", "uuid": uuid, "completed": True})
    # Single-uuid → single object; multi-uuid → array (more agent-friendly).
    print_json(results[0] if len(results) == 1 else results, args.pretty)


def cmd_cancel(args):
    _require_lib()
    _validate_uuids(args.uuid)
    cmds = {u: _update_command(u) for u in args.uuid}
    results = []
    for uuid in args.uuid:
        execute_url(construct_url(cmds[uuid], {"id": uuid, "canceled": True}))
        results.append({"status": "ok", "uuid": uuid, "canceled": True})
    print_json(results[0] if len(results) == 1 else results, args.pretty)


def cmd_update(args):
    _require_lib()
    _validate_uuids([args.uuid])
    command = _update_command(args.uuid)
    is_project = command == "update-project"
    if is_project and (args.checklist or args.append_checklist or args.prepend_checklist):
        die("projects have no checklist (checklist flags work on to-dos only)",
            code="UNSUPPORTED_FOR_PROJECT")
    params: Dict[str, Any] = {"id": args.uuid}
    if args.append_notes:
        params["append-notes"] = args.append_notes
    if args.prepend_notes:
        params["prepend-notes"] = args.prepend_notes
    if args.heading:
        if is_project:
            die("projects can't go under a heading", code="UNSUPPORTED_FOR_PROJECT")
        params["heading"] = args.heading
    if args.title:
        params["title"] = args.title
    if args.notes:
        params["notes"] = args.notes
    if args.when:
        params["when"] = args.when
    if args.deadline:
        params["deadline"] = args.deadline
    if args.tags:
        params["tags"] = args.tags
    if args.list:
        # Things URL scheme update accepts list-id (UUID).
        # Resolve a name to UUID via things.py if needed.
        if is_uuid(args.list):
            params["list-id"] = args.list
        else:
            target = args.list.strip()
            match = next((p for p in (things.projects() or [])
                          if (p.get("title") or "").strip() == target), None)
            if not match:
                match = next((a for a in (things.areas() or [])
                              if (a.get("title") or "").strip() == target), None)
            if not match:
                die(f'no project/area named "{args.list}"',
                    code="DESTINATION_NOT_FOUND")
            params["list-id"] = match["uuid"]
    if is_project and "list-id" in params:
        # update-project moves between areas only, via area-id
        params["area-id"] = params.pop("list-id")
    if args.checklist:
        params["checklist-items"] = "\n".join(args.checklist)
    if args.append_checklist:
        params["append-checklist-items"] = "\n".join(args.append_checklist)
    if args.prepend_checklist:
        params["prepend-checklist-items"] = "\n".join(args.prepend_checklist)
    execute_url(construct_url(command, params))
    out = {"status": "ok", "uuid": args.uuid}
    if is_project:
        out["type"] = "project"
    print_json(out, args.pretty)


def cmd_tag_add(args):
    _require_lib()
    _validate_uuids([args.uuid])
    todo = things.get(args.uuid)
    if not todo:
        die(f"todo not found: {args.uuid}", code="NOT_FOUND")
    current = set(todo.get("tags") or [])
    new = current | set(args.tags)
    execute_url(construct_url(
        "update", {"id": args.uuid, "tags": ",".join(sorted(new))}))
    print_json({"status": "ok", "uuid": args.uuid, "tags": sorted(new)},
               args.pretty)


def cmd_tag_remove(args):
    _require_lib()
    _validate_uuids([args.uuid])
    todo = things.get(args.uuid)
    if not todo:
        die(f"todo not found: {args.uuid}", code="NOT_FOUND")
    current = set(todo.get("tags") or [])
    new = current - set(args.tags)
    execute_url(construct_url(
        "update", {"id": args.uuid, "tags": ",".join(sorted(new))}))
    print_json({"status": "ok", "uuid": args.uuid, "tags": sorted(new)},
               args.pretty)



# ============================================================================
# reorder — put items in a given order (Things has no positional move)
# ============================================================================
# Facts it relies on (verified on Things 3.x, 29.12.2026):
#   * update --heading H   puts a to-do at the END of H;
#     a no-op if the to-do is already under H -> bounce out first.
#   * update --list P (no heading) puts a to-do above all headings of P.
#   * update-project area-id=A puts a project at the TOP of area A;
#     a no-op if it is already in A -> bounce via another area first.
#   * The on-screen order is the "index" column in SQLite.

def _db_path() -> str:
    try:
        from things.database import Database
        return Database().filepath
    except Exception:
        import glob, os
        hits = glob.glob(os.path.expanduser(
            "~/Library/Group Containers/JLMPQHK86H.com.culturedcode.ThingsMac/"
            "ThingsData-*/Things Database.thingsdatabase/main.sqlite"))
        if not hits:
            die("Things database not found", code="NO_DB")
        return hits[0]


def _sql(query: str, args: tuple = ()) -> list:
    import sqlite3
    con = sqlite3.connect(f"file:{_db_path()}?mode=ro", uri=True)
    try:
        return con.execute(query, args).fetchall()
    finally:
        con.close()


def _resolve_project(value: str) -> str:
    rows = _sql("SELECT uuid FROM TMTask WHERE type=1 AND trashed=0 AND status=0 "
                "AND (uuid=? OR trim(title)=?)", (value, value.strip()))
    if len(rows) != 1:
        die(f'project "{value}": {"not found" if not rows else "ambiguous"}',
            code="PROJECT_NOT_FOUND")
    return rows[0][0]


def _resolve_area(value: str) -> str:
    rows = _sql("SELECT uuid FROM TMArea WHERE uuid=? OR trim(title)=?",
                (value, value.strip()))
    if len(rows) != 1:
        die(f'area "{value}": {"not found" if not rows else "ambiguous"}',
            code="AREA_NOT_FOUND")
    return rows[0][0]


def _headings(project: str) -> Dict[str, str]:
    """title -> uuid of open headings of a project, in screen order."""
    rows = _sql('SELECT uuid, title FROM TMTask WHERE type=2 AND project=? AND trashed=0 '
                'AND status=0 ORDER BY "index"', (project,))
    out: Dict[str, str] = {}
    for u, t in rows:
        if t in out:
            die(f'two headings named "{t}" in the project; rename one first',
                code="AMBIGUOUS_HEADING")
        out[t] = u
    return out


def _heading_items(heading_uuid: str) -> List[str]:
    return [r[0] for r in _sql(
        'SELECT uuid FROM TMTask WHERE heading=? AND type=0 AND trashed=0 AND status=0 '
        'ORDER BY "index"', (heading_uuid,))]


def _area_projects(area: str) -> List[str]:
    return [r[0] for r in _sql(
        'SELECT uuid FROM TMTask WHERE type=1 AND area=? AND trashed=0 AND status=0 '
        'ORDER BY "index"', (area,))]


def _titles(uuids: List[str]) -> Dict[str, str]:
    if not uuids:
        return {}
    q = ",".join("?" * len(uuids))
    return {u: t for u, t in _sql(f"SELECT uuid, title FROM TMTask WHERE uuid IN ({q})",
                                  tuple(uuids))}


def _wait_order(read, want: List[str], timeout_s: float = 15.0) -> List[str]:
    deadline = time.monotonic() + timeout_s
    got = read()
    while got != want and time.monotonic() < deadline:
        time.sleep(0.5)
        got = read()
    return got


def _reorder_headings(args, plan: Dict[str, List[str]]) -> None:
    project = _resolve_project(args.project)
    heads = _headings(project)
    for h in plan:
        if h not in heads:
            die(f'no heading "{h}" in the project (have: {", ".join(heads)})',
                code="HEADING_NOT_FOUND")
    seen: Dict[str, str] = {}
    for h, items in plan.items():
        for u in items:
            if not is_uuid(u):
                die(f'"{u}" under "{h}" is not a Things UUID', code="INVALID_UUID")
            if u in seen:
                die(f"{u} is listed twice", code="DUPLICATE")
            seen[u] = h
    known = _sql("SELECT t.uuid, h.project FROM TMTask t LEFT JOIN TMTask h ON h.uuid=t.heading "
                 "WHERE t.type=0 AND t.trashed=0 AND t.uuid IN (%s)" % ",".join("?" * len(seen)),
                 tuple(seen)) if seen else []
    found = {u for u, _ in known}
    missing = [u for u in seen if u not in found]
    if missing:
        die(f"not open to-dos: {', '.join(missing)}", code="NOT_FOUND")
    current = {h: _heading_items(heads[h]) for h in plan}
    # Every open item of a listed heading must be placed somewhere: an unlisted one
    # would silently end up above the reordered block.
    for h, items in current.items():
        leftover = [u for u in items if u not in seen]
        if leftover:
            t = _titles(leftover)
            die(f'heading "{h}" also holds items you did not list: '
                + "; ".join(f"{u} {t.get(u, '')}" for u in leftover)
                + " — list them (under this or another heading)", code="UNLISTED_ITEMS")
    moves = []
    for h, want in plan.items():
        have = current[h]
        k = 0  # items already at the top in the right order stay put
        while k < len(want) and k < len(have) and want[k] == have[k]:
            k += 1
        for u in want[k:]:
            moves.append((u, h))
    if args.dry_run:
        t = _titles([u for u, _ in moves])
        print_json({"status": "dry-run", "moves": [
            {"uuid": u, "title": t.get(u), "heading": h} for u, h in moves]}, args.pretty)
        return
    _require_lib()
    where = {u: next((h for h, items in current.items() if u in items), None) for u in seen}
    for u, h in moves:
        if where.get(u) == h or _sql("SELECT 1 FROM TMTask WHERE uuid=? AND heading=?",
                                      (u, heads[h])):
            # already under H: bounce to the project top, else the move is a no-op
            execute_url(construct_url("update", {"id": u, "list-id": project}))
            time.sleep(args.delay)
        execute_url(construct_url("update", {"id": u, "heading": h}))
        time.sleep(args.delay)
    result, ok = {}, True
    for h, want in plan.items():
        got = _wait_order(lambda: _heading_items(heads[h]), want)
        result[h] = got
        ok = ok and got == want
    out = {"status": "ok" if ok else "mismatch", "moved": len(moves)}
    if not ok:
        t = _titles([u for v in result.values() for u in v])
        out["order"] = {h: [f"{u} {t.get(u, '')}" for u in v] for h, v in result.items()}
    print_json(out, args.pretty)
    if not ok:
        sys.exit(1)


def _reorder_area(args, want: List[str]) -> None:
    area = _resolve_area(args.area)
    have = _area_projects(area)
    if len(set(want)) != len(want):
        die("a project is listed twice", code="DUPLICATE")
    extra = [u for u in want if u not in have]
    if extra:
        die(f"not open projects of this area: {', '.join(extra)}", code="NOT_FOUND")
    leftover = [u for u in have if u not in want]
    if leftover:
        t = _titles(leftover)
        die("the area also holds projects you did not list: "
            + "; ".join(f"{u} {t.get(u, '')}" for u in leftover), code="UNLISTED_ITEMS")
    # Projects land at the TOP when moved into an area, so move in reverse;
    # a tail already in place stays put.
    k = 0
    while k < len(want) and want[-1 - k] == have[-1 - k]:
        k += 1
    todo = list(reversed(want[:len(want) - k]))
    if args.via_area:
        via = _resolve_area(args.via_area)
    else:
        others = [r[0] for r in _sql('SELECT uuid FROM TMArea WHERE uuid<>? ORDER BY "index"', (area,))]
        if not others:
            die("need another area to bounce through (--via-area)", code="NO_VIA_AREA")
        via = others[0]
    if via == area:
        die("--via-area must differ from --area", code="BAD_VIA_AREA")
    if args.dry_run:
        t = _titles(todo)
        print_json({"status": "dry-run", "via_area": via,
                    "moves_in_this_order": [f"{u} {t.get(u, '')}" for u in todo]}, args.pretty)
        return
    _require_lib()
    for u in todo:
        execute_url(construct_url("update-project", {"id": u, "area-id": via}))
        time.sleep(args.delay)
        execute_url(construct_url("update-project", {"id": u, "area-id": area}))
        time.sleep(args.delay)
    got = _wait_order(lambda: _area_projects(area), want)
    out = {"status": "ok" if got == want else "mismatch", "moved": len(todo)}
    if got != want:
        t = _titles(got)
        out["order"] = [f"{u} {t.get(u, '')}" for u in got]
    print_json(out, args.pretty)
    if got != want:
        sys.exit(1)


def cmd_reorder(args):
    if bool(args.project) == bool(args.area):
        die("give exactly one of --project (to-dos under headings) or --area (projects)",
            code="BAD_ARGS")
    raw = sys.stdin.read() if args.stdin else None
    if args.area:
        if raw is not None:
            data = json.loads(raw)
            want = data if isinstance(data, list) else data.get("projects", [])
        else:
            want = args.uuid
        if not want:
            die("list the projects in the wanted order", code="BAD_ARGS")
        for u in want:
            if not is_uuid(u):
                die(f'"{u}" is not a Things UUID', code="INVALID_UUID")
        _reorder_area(args, want)
        return
    if raw is not None:
        try:
            plan = json.loads(raw, object_pairs_hook=dict)
        except json.JSONDecodeError as e:
            die(f"stdin is not JSON: {e}", code="BAD_JSON")
        if not isinstance(plan, dict):
            die('stdin must be {"<heading title>": [uuid, ...], ...}', code="BAD_JSON")
    else:
        if not args.heading or not args.uuid:
            die("give --heading H and the uuids in order, or --stdin with a JSON plan",
                code="BAD_ARGS")
        plan = {args.heading: args.uuid}
    _reorder_headings(args, plan)

def cmd_show(args):
    params: Dict[str, Any] = {"id": args.id}
    if args.query:
        params["query"] = args.query
    execute_url(construct_url("show", params))
    print_json({"status": "ok", "showing": args.id}, args.pretty)


# ============================================================================
# Doctor (env diagnostic)
# ============================================================================

def cmd_doctor(args):
    checks = []

    # 1. things.py library
    if HAS_THINGS_LIB:
        try:
            ver = getattr(things, "__version__", "unknown")
        except Exception:
            ver = "unknown"
        checks.append({"check": "things.py library", "status": "ok",
                       "detail": f"version {ver}"})
    else:
        checks.append({"check": "things.py library", "status": "missing",
                       "detail": "pip install things.py — read ops won't work"})

    # 2. Things 3 app reachable via osascript
    try:
        r = subprocess.run(
            ["osascript", "-e", 'tell application "Things3" to return version'],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0 and r.stdout.strip():
            checks.append({"check": "Things 3 app", "status": "ok",
                           "detail": f"version {r.stdout.strip()}"})
        else:
            checks.append({"check": "Things 3 app", "status": "unreachable",
                           "detail": (r.stderr or "").strip() or "no response"})
    except Exception as e:
        checks.append({"check": "Things 3 app", "status": "error",
                       "detail": str(e)})

    # 3. SQLite read access
    if HAS_THINGS_LIB:
        try:
            n = len(things.inbox() or [])
            checks.append({"check": "SQLite read access", "status": "ok",
                           "detail": f"reads work — {n} inbox items"})
        except Exception as e:
            checks.append({"check": "SQLite read access", "status": "error",
                           "detail": str(e)})

    # 4. Auth token (needed for update/complete/cancel/tag-*)
    if HAS_THINGS_LIB:
        try:
            token = things.token()
            if token:
                checks.append({"check": "Auth token", "status": "ok",
                               "detail": f"{len(token)}-char token available"})
            else:
                checks.append({"check": "Auth token", "status": "missing",
                               "detail": ('enable in Things → Settings → General '
                                          '→ "Enable Things URLs"')})
        except Exception as e:
            checks.append({"check": "Auth token", "status": "error",
                           "detail": str(e)})

    # 5. Single Things instance (two instances stall Things Cloud sync)
    try:
        r = subprocess.run(["pgrep", "-x", "Things3"],
                           capture_output=True, text=True, timeout=5)
        pids = [p for p in r.stdout.split() if p.strip()]
        if len(pids) <= 1:
            checks.append({"check": "Single Things instance", "status": "ok",
                           "detail": "1 running" if pids else "not running"})
        else:
            checks.append({"check": "Single Things instance", "status": "error",
                           "detail": (f"{len(pids)} instances running (pids "
                                      f"{', '.join(pids)}) — a duplicate can hold the "
                                      "sync connection and stall Things Cloud sync; "
                                      "quit the extra one")})
    except Exception as e:
        checks.append({"check": "Single Things instance", "status": "error",
                       "detail": str(e)})

    overall_ok = all(c["status"] == "ok" for c in checks)
    if args.pretty:
        sym = {"ok": "✓", "missing": "⚠", "error": "✗", "unreachable": "✗"}
        for c in checks:
            print(f"  {sym.get(c['status'], '?')} "
                  f"{c['check']:24} {c['status']:12} {c['detail']}")
        print()
        print(f"Overall: {'ALL OK' if overall_ok else 'ISSUES FOUND'}")
    else:
        print_json({"overall": "ok" if overall_ok else "issues",
                    "checks": checks})
    sys.exit(0 if overall_ok else 1)


# ============================================================================
# main / parsers
# ============================================================================

def main():
    # Shared --pretty on every subcommand (git-style: `things <cmd> --pretty`)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--pretty", "-p", action="store_true",
                        help="Pretty print JSON")

    # Read commands additionally get --grep / --limit
    read_common = argparse.ArgumentParser(add_help=False, parents=[common])
    read_common.add_argument("--grep", "-g",
                             help="Case-insensitive substring filter on title")
    read_common.add_argument("--limit", type=int,
                             help="Max items to return (default: no limit)")

    parser = argparse.ArgumentParser(
        description="Things 3 CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  things today --pretty
  things projects --items --grep "mac"
  things tasks --project "Клод код" --status done      # audit what's closed in a project
  things tasks --status done --limit 20                # recent logbook (completed + canceled)
  things tasks --tag urgent                            # open tasks tagged urgent
  things search "meeting" --limit 5
  things add "Buy milk" --when today --tags shopping --wait
  echo '[{"title":"T1"},{"title":"T2","deadline":"2026-07-01"}]' \\
      | things add --stdin --wait
  things add-project "New project" --area "Home" \\
      --todos "Step 1" --todos "Step 2"
  things complete UUID1 UUID2 UUID3
  things update UUID --list "Other Project"
  things tag-add UUID urgent important
  things tag-remove UUID someday
  things cancel UUID
  things reorder --project P --heading "Today" UUID3 UUID1 UUID2
  echo '{"Heading A":["U1","U2"],"Heading B":["U3"]}' | things reorder --project P --stdin
  things reorder --area "Health" P1 P2 P3 --dry-run
  things show today
  things doctor --pretty
""",
    )
    parser.add_argument("--version", action="version",
                        version=f"things-cli {__version__}")

    subparsers = parser.add_subparsers(dest="command", help="Commands")

    def sub(name, **kwargs):
        return subparsers.add_parser(name, parents=[common], **kwargs)

    def sub_r(name, **kwargs):
        return subparsers.add_parser(name, parents=[read_common], **kwargs)

    # ------------------- read -------------------
    sub_r("inbox", help="Get inbox todos").set_defaults(func=cmd_inbox)
    sub_r("today", help="Get today todos").set_defaults(func=cmd_today)
    sub_r("upcoming", help="Get upcoming todos").set_defaults(func=cmd_upcoming)
    sub_r("anytime", help="Get anytime todos").set_defaults(func=cmd_anytime)
    sub_r("someday", help="Get someday todos").set_defaults(func=cmd_someday)

    sp = sub_r("projects", help="Get all projects")
    sp.add_argument("--items", "-i", action="store_true",
                    help="Include each project's task titles")
    sp.add_argument("--status", choices=STATUS_CHOICES, default="incomplete",
                    help="With --items: which task statuses to list (default: incomplete)")
    sp.set_defaults(func=cmd_projects)

    sp = sub_r("tasks", help="Query todos by project/area/tag/status (the general filter)")
    sp.add_argument("--project", help="Filter by project (name OR UUID)")
    sp.add_argument("--area", help="Filter by area (name OR UUID)")
    sp.add_argument("--tag", help="Filter by tag")
    sp.add_argument("--status", choices=STATUS_CHOICES, default="incomplete",
                    help="incomplete (default) | completed | canceled | done | all")
    sp.set_defaults(func=cmd_tasks)

    sp = sub_r("areas", help="Get all areas")
    sp.add_argument("--items", "-i", action="store_true",
                    help="Include each area's projects")
    sp.set_defaults(func=cmd_areas)

    sub_r("tags", help="Get all tags").set_defaults(func=cmd_tags)

    sp = sub_r("search", help="Search todos by title/notes substring")
    sp.add_argument("query", help="Search query")
    sp.set_defaults(func=cmd_search)

    # ------------------- write ------------------
    sp = sub("add", help="Add a todo (or many via --stdin)")
    sp.add_argument("title", nargs="?",
                    help="Todo title (omit when using --stdin)")
    sp.add_argument("--notes", "-n", help="Notes / description")
    sp.add_argument("--when", "-w",
                    help="When: today | tomorrow | evening | anytime | someday | YYYY-MM-DD")
    sp.add_argument("--deadline", "-d", help="Deadline: YYYY-MM-DD")
    sp.add_argument("--tags", "-t", help="Comma-separated tags")
    sp.add_argument("--list", "-l",
                    help="Destination project/area (name OR UUID — auto-detected)")
    sp.add_argument("--heading", help="Heading inside the project (exact title); lands at its end")
    sp.add_argument("--checklist", "-c", action="append",
                    help="Checklist item (repeat the flag for multiple)")
    sp.add_argument("--stdin", action="store_true",
                    help="Read items from stdin (JSON array or NDJSON)")
    sp.add_argument("--wait", action="store_true",
                    help="Poll SQLite after write to return the real UUID(s)")
    sp.set_defaults(func=cmd_add)

    sp = sub("add-project", help="Add a project")
    sp.add_argument("title", help="Project title")
    sp.add_argument("--notes", "-n", help="Notes")
    sp.add_argument("--when", "-w", help="When to start")
    sp.add_argument("--deadline", "-d", help="Deadline")
    sp.add_argument("--tags", "-t", help="Comma-separated tags")
    sp.add_argument("--area", "-a",
                    help="Destination area (name OR UUID — auto-detected)")
    sp.add_argument("--todos", action="append",
                    help="Initial todo (repeat the flag for multiple)")
    sp.add_argument("--wait", action="store_true",
                    help="Poll SQLite after write to return the new project's UUID")
    sp.set_defaults(func=cmd_add_project)

    sp = sub("complete", help="Mark to-do(s) or project(s) as completed")
    sp.add_argument("uuid", nargs="+", help="Todo UUID(s)")
    sp.set_defaults(func=cmd_complete)

    sp = sub("cancel", help="Mark to-do(s) or project(s) as canceled (✗, not done)")
    sp.add_argument("uuid", nargs="+", help="Todo UUID(s)")
    sp.set_defaults(func=cmd_cancel)

    sp = sub("update", help="Update an existing to-do or project (type auto-detected)")
    sp.add_argument("uuid", help="To-do or project UUID")
    sp.add_argument("--append-notes", help="Append text to the existing notes (keeps them)")
    sp.add_argument("--heading", help="Move under this heading of its project (exact title); "
                                      "lands at the END of the heading")
    sp.add_argument("--prepend-notes", help="Prepend text to the existing notes (keeps them)")
    sp.add_argument("--title", help="New title")
    sp.add_argument("--notes", "-n", help="New notes")
    sp.add_argument("--when", "-w", help="New 'when'")
    sp.add_argument("--deadline", "-d", help="New deadline")
    sp.add_argument("--tags", "-t",
                    help="REPLACE tags (comma-separated). Use tag-add/tag-remove for delta.")
    sp.add_argument("--list", "-l",
                    help="Move to project/area (name OR UUID — auto-resolved)")
    sp.add_argument("--checklist", "-c", action="append",
                    help="REPLACE the checklist with these item(s) (repeat the flag). "
                         "Note: replacing drops completion state of existing items.")
    sp.add_argument("--append-checklist", action="append",
                    help="Append checklist item(s), leaving existing items untouched (repeat the flag)")
    sp.add_argument("--prepend-checklist", action="append",
                    help="Prepend checklist item(s) before existing ones (repeat the flag)")
    sp.set_defaults(func=cmd_update)

    sp = sub("tag-add", help="Add tag(s) to a todo (preserves existing tags)")
    sp.add_argument("uuid", help="Todo UUID")
    sp.add_argument("tags", nargs="+", help="Tag(s) to add")
    sp.set_defaults(func=cmd_tag_add)

    sp = sub("tag-remove", help="Remove tag(s) from a todo (preserves the rest)")
    sp.add_argument("uuid", help="Todo UUID")
    sp.add_argument("tags", nargs="+", help="Tag(s) to remove")
    sp.set_defaults(func=cmd_tag_remove)

    sp = sub("reorder", help="Put to-dos under headings, or projects in an area, in a given order")
    sp.add_argument("uuid", nargs="*", help="UUIDs in the wanted order (with --heading or --area)")
    sp.add_argument("--project", help="Project (name OR UUID) whose headings to reorder")
    sp.add_argument("--heading", help="One heading (exact title); its items = the uuids given")
    sp.add_argument("--area", help="Area (name OR UUID) whose projects to reorder")
    sp.add_argument("--via-area", help="Area to bounce projects through (default: first other area)")
    sp.add_argument("--stdin", action="store_true",
                    help='Read the plan from stdin: {"Heading": [uuid, ...], ...} '
                         '(with --project) or [uuid, ...] (with --area)')
    sp.add_argument("--dry-run", action="store_true", help="Print the moves, change nothing")
    sp.add_argument("--delay", type=float, default=0.7, help="Seconds between writes (default 0.7)")
    sp.set_defaults(func=cmd_reorder)

    sp = sub("show", help="Open something in the Things app UI")
    sp.add_argument(
        "id",
        help="Item UUID or smart-list: inbox | today | upcoming | anytime | someday | logbook | trash")
    sp.add_argument("--query", "-q", help="Filter query within that list")
    sp.set_defaults(func=cmd_show)

    sub("doctor", help="Diagnose installation (Things app, library, auth token)") \
        .set_defaults(func=cmd_doctor)

    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        sys.exit(1)
    args.func(args)


if __name__ == "__main__":
    main()
