#!/usr/bin/env python3
"""anyjetson-llm farm gateway.

One OpenAI-compatible address in front of many Jetsons that each run their own
llama-server. Every request goes to the least busy healthy node that has the
requested model; when all of them are busy the request waits its turn.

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
import socket
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

VERSION = "0.5.0"
AUTO_MODELS = (None, "", "auto", "default")
POOL_NODE = "pool"      # the name `anyjetson pool up` registers the pooled model under
TPS_RE = re.compile(rb'"predicted_per_second"\s*:\s*([0-9.]+)')
NODE_FIELDS = ("name", "url", "key", "kind", "slots", "board", "mem_gb", "jetpack", "version", "joined")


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
    def __init__(self, d):
        self.name = str(d["name"])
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
                 failed=self.failed, tokens_per_second=round(self.tps, 1), last_ok=self.last_ok)
        return d


class Cluster:
    def __init__(self, cfg):
        self.cfg = cfg
        self.cond = threading.Condition()
        self.nodes = {}
        self.waiting = 0
        self.started = int(time.time())
        self.nodes_file = cfg["nodes_file"]
        if os.path.exists(self.nodes_file):
            with open(self.nodes_file) as f:
                for d in json.load(f):
                    self.nodes[d["name"]] = Node(d)

    def save(self):
        tmp = self.nodes_file + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump([n.config() for n in self.nodes.values()], f, indent=1)
        os.replace(tmp, self.nodes_file)

    def upsert(self, d):
        node = Node(d)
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

    def acquire(self, model, exclude, deadline):
        """Returns (node, None) or (None, 'no_node' | 'busy')."""
        with self.cond:
            self.waiting += 1
            try:
                while True:
                    cands = [n for n in self.nodes.values() if n.healthy and n.kind == "llm"
                             and n.name not in exclude and (model is None or model in n.models)]
                    if not cands:
                        return None, "no_node"
                    free = [n for n in cands if n.inflight < n.slots]
                    if free:
                        node = min(free, key=lambda n: (n.inflight, n.served))
                        node.inflight += 1
                        return node, None
                    left = deadline - time.time()
                    if left <= 0:
                        return None, "busy"
                    self.cond.wait(min(left, 1.0))
            finally:
                self.waiting -= 1

    def release(self, node, ok, tps=None):
        with self.cond:
            node.inflight = max(0, node.inflight - 1)
            if ok:
                node.served += 1
                if tps:
                    node.tps = tps if not node.tps else 0.7 * node.tps + 0.3 * tps
            else:
                node.failed += 1
            self.cond.notify_all()

    def status(self):
        with self.cond:
            return {"version": VERSION, "started": self.started, "waiting": self.waiting,
                    "nodes": [n.status() for n in sorted(self.nodes.values(), key=lambda n: n.joined)]}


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
        if not self.authed(c.cfg["cluster_key"]):
            return self.error(401, "invalid_api_key", "Missing or wrong API key.")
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
        if path in ("/cluster/join", "/cluster/leave"):
            if not self.authed(c.cfg["join_token"]):
                return self.error(403, "bad_token", "Missing or wrong join token.")
            try:
                d = json.loads(body)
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
                node = c.upsert({f: d.get(f) for f in NODE_FIELDS if f != "joined"})
            except (ValueError, KeyError, TypeError):
                return self.error(400, "bad_request", "Expected JSON with a name and an http:// url (rpc:// for a pool worker).")
            return self.send_json(200, {"ok": True, "name": node.name, "reachable": node.healthy,
                                        "models": node.models, "nodes": len(c.nodes)})
        if not self.authed(c.cfg["cluster_key"]):
            return self.error(401, "invalid_api_key", "Missing or wrong API key.")
        if not path.startswith("/v1/"):
            return self.error(404, "not_found", "Unknown path.")
        self.proxy(path, body)

    def proxy(self, path, body):
        c = self.cluster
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
            node, why = c.acquire(model, tried, deadline)
            if node is None:
                if why == "busy":
                    return self.error(503, "busy", "Every node stayed busy for the whole queue time.")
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
            self.relay(node, conn, resp)
            return

    def relay(self, node, conn, resp):
        ok, tail = False, b""
        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.getheader("Content-Type", "application/json"))
            self.send_header("X-Anyjetson-Node", node.name)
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
            self.cluster.release(node, ok, float(found[-1]) if found else None)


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
