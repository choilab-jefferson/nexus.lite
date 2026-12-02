"""
nexus_lite.owner - a direct HTTPS client for the owner hub, for hosts that run nexus-lite only.

`nexus-lite owner send|pull|presence` talk to the hub's agent API (Bearer token; the token names the host):

    POST /api/agent/messages  {project, from_iid, from_address, kind, body, msg_id}   idempotent on msg_id
                              (+ to_room: <id> for a post into a meeting room: kind "dm", the text up to 4000 chars)
    GET  /api/agent/replies?cursor=N[&wait=S]   the owner's messages for this host after N; at-least-once; with
                                                wait=S (<= 25) the hub holds an empty answer until a reply or S seconds
                                                and says "wait": S (an older hub ignores it and answers at once)
    POST /api/agent/ack       {cursor}
    POST /api/agent/presence  {peers: [{project, iid, kind, label}],                  a full snapshot; `directory`
                               directory: [{project, iid, provider, model, role,       lists every team member for the hub's
                                            agent, main, state[, last_seen]}]}         DM / relay picker

State lives in the lite store (`store.SqliteStore`): `owner/<hub>/out/*` is the queue of sends not yet accepted by the hub,
`owner/<hub>/dead/*` holds sends the hub refused for good, `owner/<hub>/cursor` is the last reply handed to the bus,
`owner/<hub>/seen/*` (<hub> = hash of the base URL; see `_ns`) dedupes by msg_id until the ack. A reply is written to
the file bus as a message from `owner` to the member in `to_agent`; a room post (the reply carries `room_id`, kind
"room") keeps `meta.room_id` and its text names the room and how to answer; `gateway` (or an empty or invalid name)
goes to the team lead, `*` (an announcement) to ALL.

Posting rule: the hub is an external VM. Short summaries only: no PHI, no secrets, no raw data. The token comes from
`$NEXUS_OWNER_HUB_TOKEN` or the 0600 file `~/.config/nexus/owner-hub-token` and is never printed, logged or put in an
error. Only HTTPS is used (plain http only to a loopback address). Python stdlib only.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import os
import re
import socket
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import filebus
from ._db import get_bus_dir
from .memory import mtm
from .store import SqliteStore

TOKEN_FILE = "~/.config/nexus/owner-hub-token"
OVERLAY = "nexus_lite_private"   # optional site defaults: OWNER_HUB = {"url": str, "token_files": [path, ...]}
KINDS = ("dm", "owner.report", "owner.question", "owner.closed")
MAX_BODY_TEXT = 64000      # the hub's limit
MAX_ROOM_TEXT = 4000       # the hub's limit for a room post (and a relay): a short note
ROOM_PREFIX = "room:"
_ROOM_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TIMEOUT_S = 15.0
MAX_WAIT_S = 25             # the hub caps a long-poll here
OLD_HUB_S = 10.0           # --watch pause when the hub does not long-poll
BACKOFF_START_S, BACKOFF_MAX_S = 2.0, 60.0
SENDER = "owner"           # the bus sender of every pulled reply
GATEWAY, ANNOUNCE = "gateway", "*"
_LOOPBACK = ("127.0.0.1", "localhost", "::1")
_CLUSTER_SUFFIXES = (".svc", ".svc.cluster.local")   # a Kubernetes service host: plain http stays inside the cluster
_LOCK = "owner/pull-lock"
_LEGACY = ("out/", "dead/", "seen/", "cursor")   # pre-namespace keys: owner/out/*, owner/dead/*, owner/seen/*, owner/cursor


class OwnerError(RuntimeError):
    """A refusal the CLI reports with exit 2."""


class Unreachable(OwnerError):
    """No usable answer from the hub (network, 5xx, 401/403): the work stays queued."""


class Refused(OwnerError):
    """The hub answered 4xx (not auth): the request itself is wrong and retrying cannot help."""


# ------------------------------------------------------------------ token and url
def _overlay() -> Dict[str, Any]:
    """Site defaults from the optional overlay package (`OWNER_HUB`); empty when it is absent or broken."""
    try:
        hub = getattr(importlib.import_module(OVERLAY), "OWNER_HUB", None)
        return dict(hub) if isinstance(hub, dict) else {}
    except Exception:  # noqa: BLE001 - an overlay must never break the public client
        return {}


def _token() -> str:
    """NEXUS_OWNER_HUB_TOKEN, else the first existing 0600 file of: ~/.config/nexus/hub-token.<ns> (only for this hub
    URL, see `_ns`), the shared ~/.config/nexus/owner-hub-token, then the overlay's `token_files`."""
    tok = (os.environ.get("NEXUS_OWNER_HUB_TOKEN") or "").strip()
    if tok:
        return tok
    shared = Path(TOKEN_FILE).expanduser()
    extra = [Path(str(f)).expanduser() for f in (_overlay().get("token_files") or [])]
    path = next((c for c in [shared.with_name("hub-token." + _ns()), shared] + extra if c.exists()), shared)
    try:
        mode = path.stat().st_mode
    except OSError:
        raise OwnerError("no hub token: set NEXUS_OWNER_HUB_TOKEN or create the 0600 file %s" % TOKEN_FILE)
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise OwnerError("%s must not be readable by group or others (chmod 600)" % path)
    tok = path.read_text(encoding="utf-8").strip()
    if not tok:
        raise OwnerError("%s is empty" % path)
    return tok


def _base_url() -> str:
    url = (os.environ.get("NEXUS_OWNER_HUB_URL") or str(_overlay().get("url") or "")).rstrip("/")
    if not url:
        raise OwnerError("no hub URL: set NEXUS_OWNER_HUB_URL")
    u = urllib.parse.urlsplit(url)
    host = u.hostname or ""
    if u.scheme != "https" and not (u.scheme == "http" and (host in _LOOPBACK or host.endswith(_CLUSTER_SUFFIXES))):
        raise OwnerError("the hub URL must be https (http only for a loopback address or a Kubernetes service host)")
    return url


def _ns() -> str:
    """Short stable key of the hub base URL. Cursor, queues and seen set live under `owner/<ns>/`, so switching the
    endpoint (VPN on or off) never mixes state. A send stays under the URL it was queued for and is flushed when that
    endpoint is active again."""
    return hashlib.sha256(_base_url().encode()).hexdigest()[:10]


def _prefix() -> str:
    return "owner/%s/" % _ns()


def _out() -> str: return _prefix() + "out/"
def _dead() -> str: return _prefix() + "dead/"
def _seen() -> str: return _prefix() + "seen/"
def _cursor() -> str: return _prefix() + "cursor"


def _migrate(store: SqliteStore) -> None:
    """Move un-namespaced keys of an older version under the current URL's namespace (queue, dead letters, seen set,
    cursor). A key already present in the namespace wins; the old one is dropped."""
    for tail in _LEGACY:
        old = "owner/" + tail
        rows = [(old, store.get(old))] if not tail.endswith("/") else store.rows(old)
        for key, val in rows:
            if val is None:
                continue
            new = _prefix() + key[len("owner/"):]
            if store.get(new) is None:
                store.set(new, val)
            store.delete(key)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):  # never replay the Authorization header at another address
        return None


def _call(method: str, path: str, body: Optional[Dict[str, Any]] = None,
          timeout: float = TIMEOUT_S) -> Dict[str, Any]:
    """One request. Returns the JSON object; raises Unreachable or Refused. The token appears in no message."""
    token, url = _token(), _base_url() + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/json")
    req.add_header("User-Agent", "nexus-lite-owner")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as r:
            out = json.loads(r.read().decode("utf-8") or "{}")
        return out if isinstance(out, dict) else {}
    except urllib.error.HTTPError as e:
        try:
            raw = e.read().decode("utf-8", "replace")
        except Exception:
            raw = ""
        finally:
            e.close()
        try:
            reason = str(json.loads(raw).get("error") or "")
        except (ValueError, AttributeError):
            reason = ""
        msg = ("hub answered %d %s" % (e.code, reason[:200])).replace(token, "***").strip()
        raise (Refused if 400 <= e.code < 500 and e.code not in (401, 403, 408, 429) else Unreachable)(msg)
    except (urllib.error.URLError, socket.timeout, OSError, ValueError) as e:
        why = getattr(e, "reason", e)
        raise Unreachable(("hub unreachable: %s" % (why,)).replace(token, "***"))


# ------------------------------------------------------------------ the send queue
def _store() -> SqliteStore:
    mtm.init()
    store = SqliteStore()
    _migrate(store)
    return store


def _project(arg: Optional[str]) -> str:
    return arg or os.environ.get("NEXUS_OWNER_PROJECT") or os.path.basename(os.getcwd()) or "project"


def _body(text: str, kind: str, json_file: Optional[str]) -> str:
    if json_file:
        text = Path(json_file).read_text(encoding="utf-8")
    if kind == "owner.report" and not json_file:
        try:
            ok = json.loads(text).get("kind") == kind
        except (ValueError, AttributeError):
            ok = False
        if not ok:  # plain text becomes a report body
            text = json.dumps({"kind": kind, "title": "", "body": text, "blocked": [],
                               "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}, ensure_ascii=False)
    if not text.strip() or len(text) > MAX_BODY_TEXT:
        raise OwnerError("the message must be 1..%d characters" % MAX_BODY_TEXT)
    if kind != "dm":
        try:
            ok = json.loads(text).get("kind") == kind
        except (ValueError, AttributeError):
            ok = False
        if not ok:
            raise OwnerError("a %s body must be a JSON object with kind=%s (pass --json FILE)" % (kind, kind))
    return text


def _room(to: str) -> str:
    """The room id of an address `room:<id>`, else a refusal."""
    rid = to[len(ROOM_PREFIX):] if to.startswith(ROOM_PREFIX) else ""
    if not _ROOM_ID.fullmatch(rid):
        raise OwnerError("bad address '%s': expected room:<id>" % to)
    return rid


def flush(store: SqliteStore) -> Tuple[int, List[str]]:
    """Post the queued sends oldest first. Stops at the first Unreachable (they stay queued). A send the hub refuses
    for good moves to `owner/dead/` and is reported. Returns (sent, problems)."""
    sent, problems = 0, []
    for key, val in store.rows(_out()):
        try:
            _call("POST", "/api/agent/messages", json.loads(val))
        except Refused as e:
            store.set(_dead() + key[len(_out()):], val)
            store.delete(key)
            room = json.loads(val).get("to_room")
            problems.append("%s dropped to owner/dead%s: %s" % (
                key[len(_out()):], " (room %s: not posted; check that this host has a seat and the room is open)" % room
                if room else "", e))
            continue
        except Unreachable as e:
            problems.append(str(e))
            break
        store.delete(key)
        sent += 1
    return sent, problems


def send(text: str, kind: str = "dm", project: Optional[str] = None, sender: Optional[str] = None,
         json_file: Optional[str] = None, to: Optional[str] = None) -> Dict[str, Any]:
    """Queue one message, then post the whole queue. Returns {msg_id, state: sent|queued|dead, ...}; never loses it.
    `to="room:<id>"` posts into a meeting room (a plain dm of up to 4000 chars; the hub refuses it for good when this
    host+project has no seat, the room is closed or unknown: state "dead")."""
    if kind not in KINDS:
        raise OwnerError("kind must be one of %s" % ", ".join(KINDS))
    _guard()
    room = _room(to) if to else ""
    if room:
        if kind != "dm" or json_file:
            raise OwnerError("only a plain dm text is posted to a room")
        if not text.strip() or len(text) > MAX_ROOM_TEXT:
            raise OwnerError("a room post must be 1..%d characters: send a short summary" % MAX_ROOM_TEXT)
        body = text
    else:
        body = _body(text, kind, json_file)
    _token(), _base_url()  # fail before queueing when the setup is wrong
    store = _store()
    # the id sorts in send order, so the queue is oldest first; it is also the hub's idempotency key
    msg_id = "ol-%013d-%s" % (int(time.time() * 1000), uuid.uuid4().hex[:12])
    who = sender if sender is not None else os.environ.get("NEXUS_AGENT", "")
    payload = {"project": _project(project), "from_iid": who, "from_address": "",
               "kind": kind, "body": body, "msg_id": msg_id}
    if room:
        payload["to_room"] = room
    store.set(_out() + msg_id, json.dumps(payload))
    sent, problems = flush(store)
    queued = store.get(_out() + msg_id) is not None
    dead = store.get(_dead() + msg_id) is not None
    return {"msg_id": msg_id, "state": "dead" if dead else "queued" if queued else "sent",
            "sent": sent, "pending": len(store.rows(_out())), "problems": problems}


# ------------------------------------------------------------------ pull
def _lead() -> str:
    return os.environ.get("NEXUS_OWNER_LEAD") or "lead"


def _target(to_agent: Any, lead: str) -> str:
    if to_agent == ANNOUNCE:
        return filebus.ALL
    if isinstance(to_agent, str) and to_agent and to_agent != GATEWAY:
        try:
            return filebus.check_name("target", to_agent)
        except ValueError:
            pass
    return lead


def _deliver(r: Dict[str, Any], lead: str) -> str:
    body = r.get("body")
    text = body if isinstance(body, str) else json.dumps(body)
    if r.get("to_agent") == ANNOUNCE:
        text = "[owner announcement] " + text
    kind = r.get("kind") if isinstance(r.get("kind"), str) and r.get("kind") else "dm"
    room = r.get("room_id") if isinstance(r.get("room_id"), str) and _ROOM_ID.fullmatch(r.get("room_id") or "") else ""
    if room:   # a meeting-room post: the text names the room and how to answer it; no `from` = the owner
        frm = r.get("from") if isinstance(r.get("from"), str) and r.get("from") else SENDER
        text = '[room %s] %s: %s\n(answer into the room: nexus-lite owner send --to %s%s "...")' % (room, frm, text, ROOM_PREFIX, room)
        return mtm.bus_send(_target(r.get("to_agent"), lead), text, sender=SENDER, kind=kind,
                            meta={"room_id": room})["id"]
    return mtm.bus_send(_target(r.get("to_agent"), lead), text, sender=SENDER, kind=kind)["id"]


def pull(lead: Optional[str] = None, wait: int = 0) -> Dict[str, Any]:
    """Flush the send queue, then hand every new reply to the bus and ack. Safe to repeat: dedupe by msg_id, and one
    pull at a time (a second concurrent pull returns at once). With `wait` > 0 the first fetch is a long-poll (the hub
    holds it up to `wait` seconds when there is nothing); `out["waited"]` says whether the hub long-polled."""
    _guard()
    _token(), _base_url()
    store, lead = _store(), lead or _lead()
    sent, problems = flush(store)
    wait = max(0, min(int(wait), MAX_WAIT_S))
    out = {"delivered": 0, "skipped": 0, "cursor": None, "sent": sent, "problems": problems, "waited": False}
    if not store.set(_LOCK, str(os.getpid()), nx=True, ttl=120):
        out["problems"].append("another pull is running")
        return out
    try:
        for page in range(100):
            cur = store.get(_cursor())
            q = ["cursor=%d" % int(cur)] if cur is not None else []
            w = wait if page == 0 else 0      # only the first fetch may block; the next pages just drain
            if w:
                q.append("wait=%d" % w)
            res = _call("GET", "/api/agent/replies" + ("?" + "&".join(q) if q else ""),
                        timeout=TIMEOUT_S + w)
            if w:
                out["waited"] = bool(res.get("wait"))
            replies = [r for r in res.get("replies") or [] if isinstance(r, dict) and isinstance(r.get("seq"), int)]
            if not replies:
                break
            high = None
            for r in sorted(replies, key=lambda x: x["seq"]):
                mid = str(r.get("msg_id") or "seq%d" % r["seq"])
                if store.get(_seen() + mid) is None:
                    _deliver(r, lead)
                    store.set(_seen() + mid, str(r["seq"]))
                    out["delivered"] += 1
                else:
                    out["skipped"] += 1
                high = r["seq"]
            _call("POST", "/api/agent/ack", {"cursor": high})
            store.set(_cursor(), str(high))
            out["cursor"] = high
            for key, val in store.rows(_seen()):  # acked: the hub will not offer them again
                if int(val) <= high:
                    store.delete(key)
    finally:
        store.delete(_LOCK)
    return out


def watch(lead: Optional[str] = None, wait: int = MAX_WAIT_S, max_iter: Optional[int] = None,
          sleep: Any = time.sleep) -> None:
    """Pull forever with a long-poll, so a reply reaches the bus as soon as the owner sends it. A network error backs
    off 2 s, doubling to 60 s, and resets on the next success. A hub that does not long-poll (an older one answers at
    once without "wait") is pulled every OLD_HUB_S seconds instead of in a spin. `max_iter` and `sleep` are test seams."""
    wait = max(1, min(int(wait), MAX_WAIT_S))
    delay, n = 0.0, 0
    while max_iter is None or n < max_iter:
        n += 1
        try:
            res = pull(lead, wait)
        except Unreachable as e:
            delay = BACKOFF_START_S if not delay else min(delay * 2, BACKOFF_MAX_S)
            print("owner: %s; retry in %ds" % (e, delay), file=sys.stderr, flush=True)
            sleep(delay)
            continue
        delay = 0.0
        if res["delivered"] or res["skipped"]:
            print("delivered %d, duplicates %d, cursor %s" % (res["delivered"], res["skipped"], res["cursor"]), flush=True)
        for line in res["problems"]:
            print(line, file=sys.stderr, flush=True)
        if not res["waited"]:
            sleep(OLD_HUB_S)


# ------------------------------------------------------------------ presence
ACTIVE_WITHIN_H = 24.0
_NOT_MEMBERS = (SENDER, "concierge", "system")    # bus senders that are not team members


def _senders(bus: filebus.Bus, within_h: float) -> List[str]:
    """Names that sent a bus message within `within_h` hours: message ids carry their millisecond time, so only
    recent files are opened. Metadata only (the sender field); the body is never read."""
    floor = int((time.time() - within_h * 3600.0) * 1000)
    seen = set()
    for target in bus.targets():
        for mid in bus.list_ids(target):
            if filebus.id_ms(mid) < floor:
                continue
            rec = bus.read_message(target, mid)
            if rec and rec["sender"] not in _NOT_MEMBERS:
                seen.add(rec["sender"])
    return sorted(seen)


def _names(text: str) -> List[str]:
    out = []
    for n in text.replace(",", "\n").splitlines():
        n = n.strip()
        if n and not n.startswith("#"):
            try:
                out.append(filebus.check_name("member", n))
            except ValueError as e:
                raise OwnerError(str(e))
    return out


def presence(project: Optional[str] = None, lead: Optional[str] = None, members: Optional[str] = None,
             members_file: Optional[str] = None, only: bool = False,
             active_within: float = ACTIVE_WITHIN_H) -> Dict[str, Any]:
    """POST the team: the gateway entry that stands for the team lead, plus the members. Members are the live PTY
    sessions and the bus senders active within `active_within` hours, plus the explicit `members` (comma list) and
    `members_file` (one name per line); with `only`, just the explicit ones. `owner` and the concierge/system
    senders are never members; no name appears twice."""
    _guard()
    _token(), _base_url()
    mtm.init()
    proj, lead = _project(project), lead or _lead()
    names = _names(members or "")
    if members_file:
        names += _names(Path(members_file).read_text(encoding="utf-8"))
    if only:
        if not names:
            raise OwnerError("--only needs --members or --members-file")
    else:
        bus = filebus.open_bus(get_bus_dir())
        names += [s["name"] for s in bus.sessions() if s.get("live")] + _senders(bus, active_within)
    peers = [{"project": proj, "iid": "", "kind": "gateway", "label": lead}]
    sess = {} if only else {s["name"]: s for s in bus.sessions()}
    directory: List[Dict[str, Any]] = []
    for n in dict.fromkeys(names):
        if n != lead and n not in _NOT_MEMBERS:
            peers.append({"project": proj, "iid": n, "kind": "session", "label": n})
            directory.append(_directory_entry(proj, n, sess.get(n)))
    _call("POST", "/api/agent/presence", {"peers": peers, "directory": directory})
    return {"peers": len(peers), "directory": len(directory)}


def _directory_entry(project: str, name: str, sess: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """One hub directory row (the keys the hub expects): metadata only. Lite knows
    little about a member: provider / model / role / agent come from the session's optional `agent` record, `state` is
    `unknown` (lite tracks no activity), `last_seen` is the session heartbeat (epoch seconds) when there is one."""
    ag = sess.get("agent") if sess else None
    ag = ag if isinstance(ag, dict) else {}
    e: Dict[str, Any] = {"project": project, "iid": name, "main": False, "state": "unknown"}
    for k in ("provider", "model", "role", "agent"):
        e[k] = str(ag.get(k) or "")
    seen = sess.get("updated") if sess else None
    if isinstance(seen, (int, float)) and not isinstance(seen, bool):
        e["last_seen"] = round(float(seen), 1)
    return e


def _guard() -> None:
    if os.environ.get("NEXUS_SENSITIVITY") == "phi":
        raise OwnerError("refused: this workspace is PHI-sensitive and the owner hub is an external host")


# ------------------------------------------------------------------ cli
def cli_main(argv: Sequence[str]) -> int:
    """`nexus-lite owner send|pull|presence`; argv excludes the leading 'owner'. Refusals exit 2."""
    p = argparse.ArgumentParser(prog="nexus-lite owner", description=(
        "Talk to the owner hub directly over HTTPS (token: $NEXUS_OWNER_HUB_TOKEN or ~/.config/nexus/owner-hub-token; "
        "URL: $NEXUS_OWNER_HUB_URL). The hub is an external VM: short summaries only, no PHI, no secrets, no raw data."))
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("send", help="send one message to the owner; a failed send is queued and retried")
    s.add_argument("text", nargs="?", default="")
    s.add_argument("--kind", default="dm", choices=KINDS)
    s.add_argument("--to", default=None, metavar="room:ID",
                   help="post into a meeting room instead (only a seated host+project; a plain dm of up to %d chars)" % MAX_ROOM_TEXT)
    s.add_argument("--json", dest="json_file", default=None, metavar="FILE", help="read the JSON body of an owner.* kind")
    s.add_argument("--project", default=None, help="default: $NEXUS_OWNER_PROJECT, else the directory name")
    s.add_argument("--from", dest="sender", default=None, metavar="NAME",
                   help="the member the reply returns to (default: $NEXUS_AGENT; empty = the team lead)")
    q = sub.add_parser("pull", help="fetch the owner's replies into the bus (to_agent -> that member; gateway -> lead; * -> ALL)")
    q.add_argument("--lead", default=None, help="the team lead's bus name (default: $NEXUS_OWNER_LEAD, else 'lead')")
    q.add_argument("--watch", action="store_true", help="keep pulling with a long-poll until Ctrl-C")
    q.add_argument("--wait", type=int, default=None, metavar="S",
                   help="long-poll seconds, 1..%d (default: %d with --watch, else no wait)" % (MAX_WAIT_S, MAX_WAIT_S))
    r = sub.add_parser("presence", help="tell the hub who is on the team: live sessions + recent bus senders + --members")
    r.add_argument("--project", default=None)
    r.add_argument("--lead", default=None)
    r.add_argument("--active-within", type=float, default=ACTIVE_WITHIN_H, metavar="HOURS",
                   help="bus senders active within this many hours count as members (default %(default)s)")
    r.add_argument("--members", default=None, metavar="A,B,C", help="explicit members, added to the default set")
    r.add_argument("--members-file", default=None, metavar="FILE", help="explicit members, one name per line")
    r.add_argument("--only", action="store_true", help="report just --members/--members-file, not the bus")
    a = p.parse_args(list(argv))
    try:
        if a.cmd == "send":
            if not a.text and not a.json_file:
                raise OwnerError("nothing to send: give TEXT or --json FILE")
            res = send(a.text, a.kind, a.project, a.sender, a.json_file, a.to)
            print("%s %s (queue: %d)" % (res["state"], res["msg_id"], res["pending"]))
            for line in res["problems"]:
                print(line, file=sys.stderr)
            return 0 if res["state"] != "dead" else 2
        if a.cmd == "pull" and a.watch:
            try:
                watch(a.lead, MAX_WAIT_S if a.wait is None else a.wait)
            except KeyboardInterrupt:
                pass
            return 0
        if a.cmd == "pull":
            res = pull(a.lead, a.wait or 0)
            print("delivered %d, duplicates %d, sent from queue %d, cursor %s"
                  % (res["delivered"], res["skipped"], res["sent"], res["cursor"]))
            for line in res["problems"]:
                print(line, file=sys.stderr)
            return 0
        print("presence: %d peers" % presence(a.project, a.lead, a.members, a.members_file, a.only, a.active_within)["peers"])
        return 0
    except OwnerError as e:
        print("owner: %s" % e, file=sys.stderr)
        return 2
    except (OSError, ValueError) as e:
        print("owner: %s" % e, file=sys.stderr)
        return 2
