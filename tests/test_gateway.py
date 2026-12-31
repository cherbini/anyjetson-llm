#!/usr/bin/env python3
"""Tests the farm gateway against stand-in model servers on localhost."""
import json
import os
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "cluster"))
import gateway  # noqa: E402


class FakeNode:
    """A stand-in llama-server: /health, /v1/models, /v1/chat/completions (plain and streamed)."""

    def __init__(self, name, key, models, delay=0.0):
        self.name, self.key, self.models, self.delay = name, key, models, delay
        self.hits, self.max_parallel, self.active = [], 0, 0
        lock = threading.Lock()
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def reply(self, code, obj):
                b = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if self.path == "/health":
                    return self.reply(200, {"status": "ok"})
                if self.headers.get("Authorization") != "Bearer " + outer.key:
                    return self.reply(401, {"error": "key"})
                self.reply(200, {"data": [{"id": m} for m in outer.models]})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.headers.get("Authorization") != "Bearer " + outer.key:
                    return self.reply(401, {"error": "key"})
                with lock:
                    outer.active += 1
                    outer.max_parallel = max(outer.max_parallel, outer.active)
                    outer.hits.append(body)
                try:
                    time.sleep(outer.delay)
                    if body.get("stream"):
                        self.send_response(200)
                        self.send_header("Content-Type", "text/event-stream")
                        self.send_header("Transfer-Encoding", "chunked")
                        self.end_headers()
                        for part in ("one", "two", "three"):
                            line = ("data: " + json.dumps({"delta": part}) + "\n\n").encode()
                            self.wfile.write(b"%x\r\n%s\r\n" % (len(line), line))
                            self.wfile.flush()
                            time.sleep(0.15)
                        last = b'data: {"timings":{"predicted_per_second":12.5}}\n\ndata: [DONE]\n\n'
                        self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(last), last))
                    else:
                        self.reply(200, {"node": outer.name, "model": body.get("model"),
                                         "choices": [{"message": {"content": "hi from " + outer.name}}],
                                         "timings": {"predicted_per_second": 16.0}})
                finally:
                    with lock:
                        outer.active -= 1

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


def call(url, key=None, body=None, timeout=20):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    if key:
        req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read()), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}"), dict(e.headers)


class GatewayTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.a = FakeNode("alpha", "key-a", ["qwen4-35b-a3b", "qwen2.5-coder-7b"], delay=0.4)
        self.b = FakeNode("bravo", "key-b", ["qwen4-35b-a3b"], delay=0.4)
        self.nodes_file = os.path.join(self.tmp, "nodes.json")
        with open(self.nodes_file, "w") as f:
            json.dump([{"name": "alpha", "url": self.a.url, "key": "key-a"}], f)
        self.cfg = {"host": "127.0.0.1", "port": 0, "cluster_key": "ck", "join_token": "jt",
                    "nodes_file": self.nodes_file, "poll_seconds": 0.2, "queue_seconds": 5, "rpc_probe_seconds": 0.2}
        self.server, self.cluster = gateway.make_server(self.cfg)
        self.gw = "http://127.0.0.1:%d" % self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.wait_healthy(1)

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        for n in (self.a, self.b):
            try:
                n.stop()
            except Exception:
                pass

    def wait_healthy(self, count):
        for _ in range(60):
            if sum(1 for n in self.cluster.status()["nodes"] if n["healthy"]) >= count:
                return
            time.sleep(0.1)
        self.fail("nodes did not become healthy")

    def join_b(self):
        code, d, _ = call(self.gw + "/cluster/join", "jt", {"name": "bravo", "url": self.b.url, "key": "key-b",
                                                           "board": "Orin", "mem_gb": 62})
        self.assertEqual(code, 200, d)
        return d

    def chat(self, model="qwen4-35b-a3b", key="ck"):
        return call(self.gw + "/v1/chat/completions", key, {"model": model, "messages": []})

    def test_auth(self):
        self.assertEqual(self.chat(key="wrong")[0], 401)
        self.assertEqual(self.chat(key=None)[0], 401)
        self.assertEqual(call(self.gw + "/cluster", None)[0], 401)
        self.assertEqual(call(self.gw + "/health")[0], 200)

    def test_request_uses_node_key_and_names_node(self):
        code, d, h = self.chat()
        self.assertEqual((code, d["node"]), (200, "alpha"))     # the fake rejects any key but its own
        self.assertEqual(h.get("X-Anyjetson-Node"), "alpha")

    def test_join_requires_token_and_persists(self):
        code, _, _ = call(self.gw + "/cluster/join", "ck", {"name": "bravo", "url": self.b.url, "key": "key-b"})
        self.assertEqual(code, 403)
        d = self.join_b()
        self.assertTrue(d["reachable"])
        self.assertEqual(d["nodes"], 2)
        with open(self.nodes_file) as f:
            saved = {n["name"]: n for n in json.load(f)}
        self.assertEqual(saved["bravo"]["key"], "key-b")
        self.assertEqual(oct(os.stat(self.nodes_file).st_mode & 0o777), "0o600")
        st = call(self.gw + "/cluster", "ck")[1]
        self.assertNotIn("key", st["nodes"][0])                 # node keys never leave the head
        self.assertEqual(call(self.gw + "/cluster/join", "jt", {"name": "x y", "url": "ftp://bad"})[0], 400)

    def test_models_are_the_union(self):
        self.join_b()
        ids = [m["id"] for m in call(self.gw + "/v1/models", "ck")[1]["data"]]
        self.assertEqual(sorted(ids), ["qwen2.5-coder-7b", "qwen4-35b-a3b"])

    def test_two_requests_spread_over_two_nodes(self):
        self.join_b()
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.chat()[1]["node"])) for _ in range(2)]
        t0 = time.time()
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(out), ["alpha", "bravo"])
        self.assertLess(time.time() - t0, 0.75)                 # in parallel, not one after the other

    def test_queue_never_overloads_a_node(self):
        self.join_b()
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.chat()[0])) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(out, [200] * 6)
        self.assertEqual((self.a.max_parallel, self.b.max_parallel), (1, 1))
        self.assertEqual(len(self.a.hits) + len(self.b.hits), 6)
        self.assertEqual(abs(len(self.a.hits) - len(self.b.hits)), 0)

    def test_model_routing(self):
        self.join_b()
        for _ in range(3):
            self.assertEqual(self.chat("qwen2.5-coder-7b")[1]["node"], "alpha")   # only alpha has it
        code, d, _ = self.chat("llama-9000")
        self.assertEqual(code, 404)
        self.assertIn("qwen4-35b-a3b", d["error"]["message"])

    def test_auto_model_is_filled_in(self):
        code, d, _ = call(self.gw + "/v1/chat/completions", "ck", {"messages": []})
        self.assertEqual((code, d["model"]), (200, "qwen4-35b-a3b"))
        self.assertEqual(self.chat("auto")[1]["model"], "qwen4-35b-a3b")

    def test_failover_when_a_node_dies(self):
        self.join_b()
        self.a.stop()                                           # gateway still believes alpha is healthy
        codes = [self.chat()[0] for _ in range(3)]
        self.assertEqual(codes, [200, 200, 200])
        self.assertEqual(len(self.b.hits), 3)

    def test_busy_times_out_cleanly(self):
        self.cfg["queue_seconds"] = 0.3
        self.a.delay = 1.5
        t = threading.Thread(target=self.chat)
        t.start()
        time.sleep(0.2)
        code, d, _ = self.chat()
        self.assertEqual((code, d["error"]["type"]), (503, "busy"))
        t.join()

    def test_streaming_arrives_incrementally(self):
        self.a.delay = 0
        req = urllib.request.Request(self.gw + "/v1/chat/completions",
                                     data=json.dumps({"model": "qwen4-35b-a3b", "stream": True}).encode(),
                                     headers={"Authorization": "Bearer ck", "Content-Type": "application/json"})
        stamps, text = [], b""
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertIn("text/event-stream", r.headers["Content-Type"])
            while True:
                chunk = r.read1(4096)
                if not chunk:
                    break
                stamps.append(time.time())
                text += chunk
        self.assertIn(b'"delta": "three"', text)
        self.assertTrue(text.rstrip().endswith(b"[DONE]"))
        self.assertGreater(stamps[-1] - stamps[0], 0.25)        # not buffered into one lump
        time.sleep(0.1)
        node = self.cluster.status()["nodes"][0]
        self.assertEqual((node["inflight"], node["served"]), (0, 1))
        self.assertEqual(node["tokens_per_second"], 12.5)

    def test_only_private_machines_can_be_nodes(self):
        for url in ("http://8.8.8.8:8090", "https://api.openai.com", "http://1.1.1.1"):
            code, d, _ = call(self.gw + "/cluster/join", "jt", {"name": "cloud", "url": url, "key": "k"})
            self.assertEqual((code, d["error"]["type"]), (400, "public_address"), url)
        self.assertEqual(len(self.cluster.nodes), 1)
        for host in ("127.0.0.1", "192.168.1.175", "10.0.0.7", "100.104.233.123", "172.16.5.5"):
            self.assertTrue(gateway.is_private_host(host), host)
        for host in ("8.8.8.8", "100.128.0.1", "172.32.0.1", "no-such-host.invalid"):
            self.assertFalse(gateway.is_private_host(host), host)

    def test_pool_workers_are_listed_but_never_get_requests(self):
        import socket
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        listener.settimeout(0.05)
        port = listener.getsockname()[1]
        accepts, stop = [], threading.Event()

        def accept_loop():          # like a real worker: take each connection as it comes
            while not stop.is_set():
                try:
                    listener.accept()[0].close()
                    accepts.append(time.time())
                except OSError:
                    pass
        threading.Thread(target=accept_loop, daemon=True).start()

        code, d, _ = call(self.gw + "/cluster/join", "jt", {"name": "nano-1", "kind": "rpc", "mem_gb": 8,
                                                           "url": "rpc://127.0.0.1:%d" % port})
        self.assertEqual((code, d["reachable"]), (200, True), d)
        self.assertEqual(call(self.gw + "/cluster/join", "jt", {"name": "bad", "kind": "rpc", "url": self.a.url})[0], 400)
        st = {n["name"]: n for n in call(self.gw + "/cluster", "ck")[1]["nodes"]}
        self.assertEqual((st["nano-1"]["kind"], st["alpha"]["kind"]), ("rpc", "llm"))
        for _ in range(4):
            self.assertEqual(self.chat()[1]["node"], "alpha")
        self.assertEqual(call(self.gw + "/health")[1]["healthy"], 1)
        self.assertGreater(len(accepts), 2)                         # an idle worker is probed
        # While a pooled model is up, the worker is busy with it and must not be probed.
        call(self.gw + "/cluster/join", "jt", {"name": "pool", "url": self.b.url, "key": "key-b"})
        time.sleep(0.5)                                             # let a probe already under way finish
        mark = time.time()
        time.sleep(1.0)
        self.assertEqual([t for t in accepts if t > mark], [])
        st = {n["name"]: n for n in call(self.gw + "/cluster", "ck")[1]["nodes"]}
        self.assertEqual((st["nano-1"]["healthy"], st["nano-1"]["in_use"]), (True, True))
        # Pooled model gone and the worker really down: it is probed again and marked down.
        call(self.gw + "/cluster/leave", "jt", {"name": "pool"})
        stop.set()
        time.sleep(0.1)
        listener.close()
        time.sleep(0.9)
        st = {n["name"]: n for n in call(self.gw + "/cluster", "ck")[1]["nodes"]}
        self.assertEqual((st["nano-1"]["healthy"], st["nano-1"]["in_use"]), (False, False))

    def test_a_request_can_be_pinned_to_one_node(self):
        self.join_b()
        for _ in range(3):
            req = urllib.request.Request(self.gw + "/v1/chat/completions",
                                         data=json.dumps({"model": "auto", "messages": []}).encode(),
                                         headers={"Authorization": "Bearer ck", "Content-Type": "application/json",
                                                  "X-Anyjetson-Node": "bravo"})
            with urllib.request.urlopen(req, timeout=10) as r:
                self.assertEqual(json.load(r)["node"], "bravo")
        self.assertEqual(len(self.a.hits), 0)
        req = urllib.request.Request(self.gw + "/v1/chat/completions", data=b'{"messages": []}',
                                     headers={"Authorization": "Bearer ck", "X-Anyjetson-Node": "nobody"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 404)

    def test_leave(self):
        self.join_b()
        self.assertTrue(call(self.gw + "/cluster/leave", "jt", {"name": "bravo"})[1]["ok"])
        self.assertEqual(len(call(self.gw + "/cluster", "ck")[1]["nodes"]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=1)
