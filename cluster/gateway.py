#!/usr/bin/env python3
"""anyjetson-llm farm gateway.

One OpenAI-compatible address in front of many Jetsons that each run their own
llama-server. Every request goes to the least busy healthy node that has the
requested model; when all of them are busy the request waits its turn.

Each node belongs to a contributor. Work one person's node does for another
person is written to an append-only credit log. Credit never refuses anyone: it
only decides who goes first when the nodes are busy, after owners on their own
nodes.

Standard library only, Python 3.8+, so it runs on a stock JetPack 5 image.

Copyright 2026 John Cherbini. Licensed under the Apache License, Version 2.0.
"""
import argparse
import hmac
import http.client
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.6.0"
AUTO_MODELS = (None, "", "auto", "default")
POOL_NODE = "pool"      # the name `anyjetson pool up` registers the pooled model under
TPS_RE = re.compile(rb'"predicted_per_second"\s*:\s*([0-9.]+)')
IN_RE = re.compile(rb'"(?:prompt_n|prompt_tokens)"\s*:\s*(\d+)')
OUT_RE = re.compile(rb'"(?:predicted_n|completion_tokens)"\s*:\s*(\d+)')
ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
TRUST_LEVELS = ("own", "known")
NODE_FIELDS = ("name", "url", "key", "kind", "slots", "board", "mem_gb", "jetpack", "version", "joined", "owner")


TAILNET = ipaddress.ip_network("100.64.0.0/10")   # Tailscale and other carrier-grade NAT space


def is_private_host(host):
    """True when every address the host resolves to is on a private network.

    The farm is for machines you run yourself. This is what stops anyone, by
    mistake or on purpose, from registering a hosted model API as a "node".
    """
    try:
        addrs = {info[4][0].split("%")[0] for info in socket.getaddrinfo(host, None)}
    except (OSError, UnicodeError):
        return False
    for a in addrs:
        ip = ipaddress.ip_address(a)
        if not (ip.is_private or ip.is_loopback or ip.is_link_local or (ip.version == 4 and ip in TAILNET)):
            return False
    return bool(addrs)


class Node:
    def __init__(self, d, default_owner="owner"):
        self.name = str(d["name"])
        self.owner = str(d.get("owner") or default_owner)   # the contributor this node belongs to
        self.flags = 0
        self.url = str(d["url"]).rstrip("/")
        self.key = str(d.get("key") or "")
        # "llm": a node that answers requests. "rpc": a pool worker that lends its
        # GPU to a pooled model on the head and never answers requests itself.
        self.kind = "rpc" if d.get("kind") == "rpc" else "llm"
        self.slots = max(1, int(d.get("slots") or 1))
        self.board = d.get("board")
        self.mem_gb = d.get("mem_gb")
        self.jetpack = d.get("jetpack")
        self.version = d.get("version")
        self.joined = d.get("joined") or int(time.time())
        self.healthy = False
        self.models = []
        self.inflight = 0
        self.served = 0
        self.failed = 0
        self.tps = 0.0
        self.last_ok = 0
        self.in_use = False       # pool worker: currently serving the pooled model
        self.last_probe = 0.0

    def config(self):
        return {f: getattr(self, f) for f in NODE_FIELDS}

    def status(self):
        d = {f: getattr(self, f) for f in NODE_FIELDS if f != "key"}
        d.update(healthy=self.healthy, in_use=self.in_use, models=self.models, inflight=self.inflight, served=self.served,
                 failed=self.failed, flags=self.flags, tokens_per_second=round(self.tps, 1), last_ok=self.last_ok)
        return d


class Cluster:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cond = threading.Condition()
        self.nodes = {}
        self.waiting = 0
        self.started = int(time.time())
        self.nodes_file = cfg["nodes_file"]
        self.owner = str(cfg.get("owner") or "owner")
        if os.path.exists(self.nodes_file):
            with open(self.nodes_file) as f:
                for d in json.load(f):
                    self.nodes[d["name"]] = Node(d, self.owner)
        base = os.path.dirname(os.path.abspath(self.nodes_file))
        self.people_file = cfg.get("people_file") or os.path.join(base, "people.json")
        self.ledger_file = cfg.get("ledger_file") or os.path.join(base, "ledger.jsonl")
        self.people = {}
        if os.path.exists(self.people_file):
            with open(self.people_file) as f:
                for d in json.load(f):
                    self.people[d["id"]] = d
        self.waiters = []
        self.seq = 0
        self.ledger_lock = threading.Lock()
        self.totals = {}      # contributor -> earned, spent, own, requests
        self.load_ledger()

    # ---- contributors ----
    def save_people(self):
        tmp = self.people_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(list(self.people.values()), f, indent=1)
        os.replace(tmp, self.people_file)

    def _match(self, secret, field, owner_secret):
        """The contributor a secret belongs to, or None. Constant-time compares."""
        if not secret:
            return None
        got = secret.encode()
        found = self.owner if hmac.compare_digest(got, str(owner_secret).encode()) else None
        with self.cond:
            people = list(self.people.values())
        for d in people:
            if not d.get("revoked") and hmac.compare_digest(got, str(d[field]).encode()):
                found = d["id"]
        return found

    def who_by_key(self, secret):
        return self._match(secret, "api_key", self.cfg["cluster_key"])

    def who_by_join(self, secret):
        return self._match(secret, "join_token", self.cfg["join_token"])

    def invite(self, name, by):
        """A contributor ID with its own API key and its own join token. Asking again returns the same ones."""
        with self.cond:
            d = self.people.get(name)
            if d is None or d.get("revoked"):
                d = {"id": name, "api_key": "aj-" + secrets.token_urlsafe(32), "join_token": secrets.token_urlsafe(24),
                     "created": int(time.time()), "invited_by": by, "revoked": False}
                self.people[name] = d
                self.save_people()
            return dict(d)

    def revoke(self, name):
        """The person's key and join token stop working and their nodes leave the farm. The log keeps their history."""
        with self.cond:
            d = self.people.get(name)
            if d is None:
                return None
            d["revoked"] = True
            self.save_people()
            gone = [n.name for n in self.nodes.values() if n.owner == name]
            for n in gone:
                self.nodes.pop(n)
            if gone:
                self.save()
            self.cond.notify_all()
            return gone

    # ---- the credit log ----
    # Every piece of work is one appended line; balances are worked out from the
    # lines and never edited. (AI Horde moved to this shape after overwriting
    # balances in place gave them lock queues and no audit trail.)
    def _fold(self, e):
        if e.get("type") == "use":
            who, owner, c = e["who"], e["owner"], float(e.get("credits") or 0)
            w = self.totals.setdefault(who, {"earned": 0.0, "spent": 0.0, "own": 0.0, "requests": 0})
            o = self.totals.setdefault(owner, {"earned": 0.0, "spent": 0.0, "own": 0.0, "requests": 0})
            w["requests"] += 1
            if who == owner:
                w["own"] += e.get("out", 0) + e.get("in", 0) * self.cfg.get("input_weight", 0.2)
            else:
                w["spent"] += c
                o["earned"] += c

    def load_ledger(self):
        if not os.path.exists(self.ledger_file):
            return
        with open(self.ledger_file) as f:
            for line in f:
                try:
                    self._fold(json.loads(line))
                except (ValueError, KeyError, TypeError):
                    continue       # a torn last line after a crash is skipped, not fatal
        # A torn line has no line ending; without one the next event would be
        # glued to it and lost as well.
        with open(self.ledger_file, "rb+") as f:
            f.seek(0, os.SEEK_END)
            if f.tell():
                f.seek(-1, os.SEEK_END)
                if f.read(1) != b"\n":
                    f.write(b"\n")

    def record(self, event):
        event["t"] = int(time.time())
        with self.ledger_lock:
            fd = os.open(self.ledger_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a") as f:
                f.write(json.dumps(event, separators=(",", ":")) + "\n")
            self._fold(event)

    def balance(self, who):
        t = self.totals.get(who)
        return (t["earned"] - t["spent"]) if t else 0.0

    def credits(self):
        with self.cond:
            ids = [self.owner] + [i for i in self.people if i != self.owner]
            nodes = list(self.nodes.values())
            people = dict(self.people)
        rows = []
        for i in ids:
            t = self.totals.get(i, {"earned": 0.0, "spent": 0.0, "own": 0.0, "requests": 0})
            rows.append({"id": i, "nodes": sum(1 for n in nodes if n.owner == i),
                         "revoked": bool(people.get(i, {}).get("revoked")),
                         "earned": round(t["earned"], 1), "spent": round(t["spent"], 1),
                         "balance": round(t["earned"] - t["spent"], 1), "own_use": round(t["own"], 1),
                         "requests": t["requests"]})
        return {"input_weight": self.cfg.get("input_weight", 0.2), "people": rows}

    def save(self):
        tmp = self.nodes_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump([n.config() for n in self.nodes.values()], f, indent=1)
        os.replace(tmp, self.nodes_file)

    def upsert(self, d):
        node = Node(d, self.owner)
        with self.cond:
            old = self.nodes.get(node.name)
            if old:
                node.joined, node.served, node.failed, node.inflight = old.joined, old.served, old.failed, old.inflight
            self.nodes[node.name] = node
            self.save()
        self.probe(node)
        if node.name == POOL_NODE:
            for other in list(self.nodes.values()):
                if other.kind == "rpc":
                    self.probe(other)
        return node

    def remove(self, name):
        with self.cond:
            gone = self.nodes.pop(name, None)
            if gone:
                self.save()
            self.cond.notify_all()
        return gone is not None

    def probe(self, node):
        """A node is healthy when /health answers 200; its model list comes from /v1/models."""
        ok, models = False, []
        if node.kind == "rpc":
            # llama.cpp's RPC worker serves one connection at a time. While the
            # pooled model holds it, a probe would only time out and sit in the
            # worker's queue, so a worker in use is taken as up and left alone.
            with self.cond:
                pooled = self.nodes.get(POOL_NODE)
                if pooled is not None and pooled.healthy:
                    node.healthy, node.in_use, node.last_ok = True, True, int(time.time())
                    return
                node.in_use = False
                if time.time() - node.last_probe < self.cfg.get("rpc_probe_seconds", 30):
                    return
                node.last_probe = time.time()
            u = urllib.parse.urlsplit(node.url)
            try:
                socket.create_connection((u.hostname, u.port or 50052), timeout=3).close()
                ok = True
            except OSError:
                ok = False
            with self.cond:
                node.healthy = ok
                if ok:
                    node.last_ok = int(time.time())
            return
        try:
            status, _ = fetch(node.url + "/health", None, 4)
            if status == 200:
                ok = True
                status, body = fetch(node.url + "/v1/models", node.key, 6)
                if status == 200:
                    models = [m["id"] for m in json.loads(body).get("data", []) if "id" in m]
        except (OSError, ValueError, http.client.HTTPException):
            ok = False
        with self.cond:
            node.healthy = ok
            if ok:
                node.last_ok = int(time.time())
                if models:
                    node.models = models
            self.cond.notify_all()

    def poll_forever(self):
        while True:
            for node in list(self.nodes.values()):
                self.probe(node)
            time.sleep(self.cfg.get("poll_seconds", 10))

    def all_models(self):
        with self.cond:
            seen = []
            for n in self.nodes.values():
                if n.healthy:
                    seen.extend(m for m in n.models if m not in seen)
            return seen

    @staticmethod
    def _fits(n, w):
        return (n.healthy and n.kind == "llm" and n.name not in w["exclude"]
                and (w["model"] is None or w["model"] in n.models)
                and (not w["only_own"] or n.owner == w["who"]))

    def _rank(self, w, n):
        # Who goes first when a node frees up: its owner, then whoever has given
        # the farm the most, then whoever has waited longest.
        return (0 if n.owner == w["who"] else 1, -self.balance(w["who"]), w["seq"])

    def acquire(self, model, exclude, deadline, who=None, only_own=False):
        """Returns (node, None) or (None, 'no_node' | 'busy')."""
        with self.cond:
            self.waiting += 1
            self.seq += 1
            me = {"model": model, "exclude": exclude, "who": who, "only_own": only_own, "seq": self.seq}
            self.waiters.append(me)
            try:
                while True:
                    cands = [n for n in self.nodes.values() if self._fits(n, me)]
                    if not cands:
                        return None, "no_node"
                    free = sorted((n for n in cands if n.inflight < n.slots),
                                  key=lambda n: (0 if n.owner == who else 1, n.inflight, n.served))
                    for node in free:
                        mine = self._rank(me, node)
                        if any(o is not me and self._fits(node, o) and self._rank(o, node) < mine for o in self.waiters):
                            continue      # someone ahead of this request wants the same node
                        node.inflight += 1
                        return node, None
                    left = deadline - time.time()
                    if left <= 0:
                        return None, "busy"
                    self.cond.wait(min(left, 1.0))
            finally:
                self.waiters.remove(me)
                self.waiting -= 1
                self.cond.notify_all()

    def release(self, node, ok, tps=None, tokens_out=0):
        suspect = False
        with self.cond:
            node.inflight = max(0, node.inflight - 1)
            if ok:
                node.served += 1
                if tps:
                    # A node cannot suddenly be several times faster than itself.
                    # A reply that claims so is counted, kept out of the average,
                    # and written to the log for a person to look at.
                    limit = self.cfg.get("suspect_tps", 1000)
                    if tokens_out >= 16 and (tps > limit or (node.served > 5 and node.tps and tps > 4 * node.tps)):
                        node.flags += 1
                        suspect = True
                    else:
                        node.tps = tps if not node.tps else 0.7 * node.tps + 0.3 * tps
            else:
                node.failed += 1
            self.cond.notify_all()
        if suspect:
            self.record({"type": "flag", "node": node.name, "owner": node.owner, "why": "too_fast", "tps": tps})

    def status(self):
        with self.cond:
            return {"version": VERSION, "started": self.started, "waiting": self.waiting,
                    "nodes": [n.status() for n in sorted(self.nodes.values(), key=lambda n: n.joined)]}


def advise(addr, mem_gb, wired, pool_below_gb=6):
    """Which role suits a board that is about to join, with the reason in one line.

    Pooling only pays on a wired switch next to the head, and only for a board
    too small to run a useful model alone. Everything else is a farm node.
    """
    try:
        remote = ipaddress.ip_address(addr) in TAILNET
    except ValueError:
        remote = True
    if remote:
        return "farm", "it reaches the head over Tailscale, and pooling needs a wired switch beside the head"
    if not wired:
        return "farm", "it is on Wi-Fi, and pooling needs a wired link to the head"
    if mem_gb and mem_gb < pool_below_gb:
        return "pool-worker", ("with %d GB it is too small to run a useful model alone, so it lends its memory "
                               "to a bigger model on the head" % mem_gb)
    return "farm", "with %d GB it can run its own model and answer requests by itself" % mem_gb


def fetch(url, key, timeout):
    u = urllib.parse.urlsplit(url)
    conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=timeout)
    try:
        conn.request("GET", u.path or "/", headers={"Authorization": "Bearer " + key} if key else {})
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "anyjetson-gateway/" + VERSION
    cluster = None  # set in main()

    def log_message(self, fmt, *args):
        if self.cluster.cfg.get("log_requests"):
            super().log_message(fmt, *args)

    # ---- helpers ----
    def send_json(self, code, obj, extra=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def error(self, code, kind, message):
        self.send_json(code, {"error": {"message": message, "type": kind, "code": code}})

    def bearer(self):
        h = self.headers.get("Authorization", "")
        return h[7:].strip() if h.lower().startswith("bearer ") else ""

    def authed(self, secret):
        return bool(secret) and hmac.compare_digest(self.bearer().encode(), str(secret).encode())

    def read_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > self.cluster.cfg.get("max_body_bytes", 64 * 1024 * 1024):
            return None
        return self.rfile.read(n) if n else b""

    # ---- routes ----
    def do_GET(self):
        c = self.cluster
        path = urllib.parse.urlsplit(self.path).path
        if path == "/health":
            st = c.status()
            healthy = sum(1 for n in st["nodes"] if n["healthy"] and n["kind"] == "llm")
            return self.send_json(200 if healthy else 503, {"status": "ok" if healthy else "no healthy nodes",
                                                             "nodes": len(st["nodes"]), "healthy": healthy})
        who = c.who_by_key(self.bearer())
        if who is None:
            return self.error(401, "invalid_api_key", "Missing or wrong API key.")
        if path == "/cluster/credits":
            return self.send_json(200, dict(c.credits(), you=who))
        if path in ("/v1/models", "/models"):
            return self.send_json(200, {"object": "list", "data": [
                {"id": m, "object": "model", "owned_by": "anyjetson"} for m in c.all_models()]})
        if path == "/cluster":
            return self.send_json(200, c.status())
        return self.error(404, "not_found", "Unknown path.")

    def do_POST(self):
        c = self.cluster
        path = urllib.parse.urlsplit(self.path).path
        body = self.read_body()
        if body is None:
            return self.error(413, "too_large", "Request body is too large.")
        if path in ("/cluster/invite", "/cluster/revoke"):
            # Only the farm's owner hands out or withdraws contributor IDs.
            if not self.authed(c.cfg["cluster_key"]):
                return self.error(403, "owner_only", "Only the farm owner's key can do this.")
            try:
                name = str(json.loads(body)["name"])
            except (ValueError, KeyError, TypeError):
                return self.error(400, "bad_request", "Expected JSON with a name.")
            if not ID_RE.match(name) or name == c.owner:
                return self.error(400, "bad_name", "A contributor ID is 1 to 32 lowercase letters, digits, dash or underscore.")
            if path == "/cluster/revoke":
                gone = c.revoke(name)
                if gone is None:
                    return self.error(404, "no_such_person", "No contributor named '%s'." % name)
                return self.send_json(200, {"ok": True, "removed_nodes": gone})
            d = c.invite(name, c.owner)
            return self.send_json(200, {"id": d["id"], "api_key": d["api_key"], "join_token": d["join_token"]})
        if path == "/cluster/advise":
            who = c.who_by_join(self.bearer())
            if who is None:
                return self.error(403, "bad_token", "Missing or wrong join token.")
            try:
                d = json.loads(body or b"{}")
                mem, wired = float(d.get("mem_gb") or 0), bool(d.get("wired"))
            except (ValueError, TypeError, AttributeError):
                return self.error(400, "bad_request", "Expected JSON with mem_gb and wired.")
            role, reason = advise(self.client_address[0], mem, wired, c.cfg.get("pool_below_gb", 6))
            return self.send_json(200, {"role": role, "reason": reason, "contributor": who})
        if path in ("/cluster/join", "/cluster/leave"):
            who = c.who_by_join(self.bearer())
            if who is None:
                return self.error(403, "bad_token", "Missing or wrong join token.")
            try:
                d = json.loads(body)
                with c.cond:
                    held = c.nodes.get(str(d["name"]))
                # A join token only ever acts on its own contributor's nodes.
                if held is not None and held.owner != who and not (path == "/cluster/leave" and who == c.owner):
                    return self.error(409, "name_taken", "Another contributor already has a node with that name. "
                                                         "Pick another with --name.")
                if path == "/cluster/leave":
                    return self.send_json(200, {"ok": c.remove(str(d["name"]))})
                scheme = "rpc" if d.get("kind") == "rpc" else "https?"
                if not re.match(r"^%s://[^/\s]+$" % scheme, str(d["url"]).rstrip("/")):
                    raise ValueError("url")
                if not re.match(r"^[A-Za-z0-9._-]{1,63}$", str(d["name"])):
                    raise ValueError("name")
                host = urllib.parse.urlsplit(str(d["url"])).hostname or ""
                if not c.cfg.get("allow_public_nodes") and not is_private_host(host):
                    return self.error(400, "public_address",
                                      "Nodes must be on a private network (LAN or Tailscale). "
                                      "This farm does not forward to hosted services.")
                node = c.upsert(dict({f: d.get(f) for f in NODE_FIELDS if f != "joined"}, owner=who))
            except (ValueError, KeyError, TypeError):
                return self.error(400, "bad_request", "Expected JSON with a name and an http:// url (rpc:// for a pool worker).")
            return self.send_json(200, {"ok": True, "name": node.name, "reachable": node.healthy, "owner": node.owner,
                                        "models": node.models, "nodes": len(c.nodes)})
        who = c.who_by_key(self.bearer())
        if who is None:
            return self.error(401, "invalid_api_key", "Missing or wrong API key.")
        if not path.startswith("/v1/"):
            return self.error(404, "not_found", "Unknown path.")
        self.proxy(path, body, who)

    def proxy(self, path, body, who):
        c = self.cluster
        # X-Anyjetson-Trust says how far a request may travel: "own" keeps it on
        # the caller's own nodes, "known" (the default) lets any member's node
        # take it. A request is never sent wider than it asked for: with no node
        # inside the limit it fails instead.
        trust = (self.headers.get("X-Anyjetson-Trust") or "known").strip().lower()
        if trust not in TRUST_LEVELS:
            return self.error(400, "bad_trust", "X-Anyjetson-Trust must be one of: %s." % ", ".join(TRUST_LEVELS))
        only_own = trust == "own"
        payload, model = None, None
        if body and "json" in self.headers.get("Content-Type", "application/json"):
            try:
                payload = json.loads(body)
                model = payload.get("model") if isinstance(payload, dict) else None
            except ValueError:
                return self.error(400, "bad_request", "Body is not valid JSON.")
        if model in AUTO_MODELS:
            model = None
        elif model not in c.all_models():
            return self.error(404, "model_not_found",
                              "No healthy node has model '%s'. Available: %s" % (model, ", ".join(c.all_models()) or "none"))
        deadline = time.time() + c.cfg.get("queue_seconds", 900)
        tried = set()
        # X-Anyjetson-Node pins a request to one node: for benchmarks, and for
        # checking one node's work against another's.
        pin = self.headers.get("X-Anyjetson-Node")
        if pin:
            with c.cond:
                target = c.nodes.get(pin)
                if target is None or target.kind != "llm":
                    return self.error(404, "no_such_node", "No node named '%s' answers requests." % pin)
                tried = set(c.nodes) - {pin}
        while True:
            node, why = c.acquire(model, tried, deadline, who, only_own)
            if node is None:
                if why == "busy":
                    return self.error(503, "busy", "Every node stayed busy for the whole queue time.")
                if only_own:
                    return self.error(503, "no_own_node", "None of your own nodes can take this request, and "
                                                          "X-Anyjetson-Trust: own keeps it off everyone else's.")
                return self.error(503, "no_node", "No healthy node can take this request.")
            send = body
            if model is None and isinstance(payload, dict) and node.models:
                send = json.dumps(dict(payload, model=node.models[0])).encode()
            u = urllib.parse.urlsplit(node.url)
            conn = http.client.HTTPConnection(u.hostname, u.port or 80, timeout=c.cfg.get("upstream_seconds", 1800))
            try:
                conn.request("POST", self.path, body=send, headers={
                    "Content-Type": self.headers.get("Content-Type", "application/json"),
                    "Accept": self.headers.get("Accept", "*/*"),
                    "Authorization": "Bearer " + node.key})
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException):
                # Nothing has gone to the client yet, so another node can take it.
                conn.close()
                c.release(node, ok=False)
                with c.cond:
                    node.healthy = False
                tried.add(node.name)
                continue
            self.relay(node, conn, resp, who, model or (node.models[0] if node.models else None))
            return

    def relay(self, node, conn, resp, who, model):
        ok, tail = False, b""
        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
            self.send_header("X-Anyjetson-Node", node.name)
            self.send_header("X-Anyjetson-Owner", node.owner)
            length = resp.getheader("Content-Length")
            if length is not None:
                self.send_header("Content-Length", length)
            else:
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            while True:
                chunk = resp.read1(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
                self.wfile.flush()
                tail = (tail + chunk)[-8192:]
            ok = resp.status < 500
        except (OSError, http.client.HTTPException):
            # The client went away or the node dropped mid-reply; closing the
            # upstream connection stops the node generating for nobody.
            self.close_connection = True
        finally:
            conn.close()
            found = TPS_RE.findall(tail)
            t_in, t_out = IN_RE.findall(tail), OUT_RE.findall(tail)
            n_in, n_out = (int(t_in[-1]) if t_in else 0), (int(t_out[-1]) if t_out else 0)
            self.cluster.release(node, ok, float(found[-1]) if found else None, n_out)
            if ok and resp.status < 400 and (n_in or n_out):
                c = self.cluster
                cost = 0.0 if who == node.owner else round(n_out + n_in * c.cfg.get("input_weight", 0.2), 1)
                c.record({"type": "use", "who": who, "node": node.name, "owner": node.owner, "model": model,
                          "in": n_in, "out": n_out, "credits": cost})


def load_config(path):
    with open(path) as f:
        cfg = json.load(f)
    for k in ("cluster_key", "join_token", "nodes_file"):
        if not cfg.get(k):
            raise SystemExit("gateway config %s is missing %s" % (path, k))
    return cfg


def make_server(cfg):
    cluster = Cluster(cfg)
    handler = type("BoundHandler", (Handler,), {"cluster": cluster})
    server = ThreadingHTTPServer((cfg.get("host", "0.0.0.0"), int(cfg.get("port", 8900))), handler)
    server.daemon_threads = True
    threading.Thread(target=cluster.poll_forever, daemon=True).start()
    return server, cluster


def main():
    ap = argparse.ArgumentParser(description="anyjetson-llm farm gateway")
    ap.add_argument("--config", default="/etc/anyjetson/gateway.json")
    args = ap.parse_args()
    server, cluster = make_server(load_config(args.config))
    print("anyjetson gateway %s on port %d with %d node(s)" % (VERSION, server.server_address[1], len(cluster.nodes)),
          flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
