"""Offline tests against a small fake RPC server."""
import collections
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import bench


class FakeRpc:
    def __init__(self, delay=0.0, slot=1000, fail_every=0, status=429, body=None, genesis="G"):
        fake, self.count, self.seen = self, 0, []

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            disable_nagle_algorithm = True

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.seen.append((req["method"], self.path, self.headers.get("x-api-key")))
                time.sleep(delay)
                fake.count += 1
                failed = fail_every and fake.count % fail_every == 0
                result = {"getGenesisHash": genesis, "getSlot": slot}.get(req["method"], "ok")
                raw = (body or json.dumps({"jsonrpc": "2.0", "id": 1, "result": result})).encode()
                self.send_response(status if failed else 200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, args=(0.01,), daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.srv.shutdown()
        self.srv.server_close()


SLOT = {"getSlot": ("getSlot", [])}


class Case(unittest.TestCase):
    def endpoint(self, name, url, **kw):
        ep = bench.Endpoint(name, url, **kw)
        self.addCleanup(ep.close)
        return ep


class Stats(unittest.TestCase):
    def test_percentile_is_nearest_rank(self):
        v = list(range(1, 101))
        self.assertEqual([bench.percentile(v, p) for p in (50, 95, 99, 100)], [50, 95, 99, 100])
        self.assertEqual(bench.percentile([7], 99), 7)

    def test_p99_is_hidden_when_there_are_too_few_samples(self):
        none = collections.Counter()
        self.assertIsNone(bench.summarize([1.0] * 99, none)["p99"])
        self.assertEqual(bench.summarize([1.0] * 100, none)["p99"], 1.0)

    def test_clear_gap_and_noise_are_told_apart(self):
        a = [50 + i % 7 for i in range(100)]
        self.assertEqual(bench.compare({"a": a, "b": list(reversed(a))})["b"], "no clear difference")
        self.assertRegex(bench.compare({"a": a, "b": [x + 20 for x in a]})["b"], r"^\+\d+ to \+\d+ ms$")
        self.assertEqual(bench.compare({"a": a, "b": [1.0] * 3}), {})


class Measure(Case):
    def test_slower_endpoint_is_reported_as_slower(self):
        with FakeRpc() as fast, FakeRpc(delay=0.03) as slow:
            r = bench.run([self.endpoint("fast", fast.url), self.endpoint("slow", slow.url)], SLOT, 20, 1000, 0)
        rows = r["methods"]["getSlot"]
        self.assertGreater(rows["slow"]["p50"], 29)
        self.assertEqual(rows["fast"]["verdict"], "lowest p50")
        self.assertIn("ms", rows["slow"]["verdict"])

    def test_errors_are_counted_and_kept_out_of_latency(self):
        with FakeRpc(fail_every=4) as s:
            times, errors = bench.measure_latency([self.endpoint("s", s.url)], SLOT, 40, 1000, warmup=0)
        self.assertEqual(len(times["getSlot"]["s"]), 30)
        self.assertEqual(errors["getSlot"]["s"], {"HTTP 429": 10})
        self.assertEqual(s.count, 40)  # no hidden retries

    def test_error_labels(self):
        for body, label in (("<html>", "not JSON"), ('{"error":{"code":-32601}}', "RPC -32601"), ("[]", "bad reply")):
            with self.subTest(label), FakeRpc(body=body) as s, self.assertRaisesRegex(bench.CallError, label):
                self.endpoint("s", s.url).call("getSlot", [])

    def test_timeout_and_refused_connection(self):
        with FakeRpc(delay=0.4) as s, self.assertRaisesRegex(bench.CallError, "timeout"):
            self.endpoint("s", s.url, timeout=0.05).call("getSlot", [])
        with self.assertRaisesRegex(bench.CallError, "connection"):
            self.endpoint("s", s.url).call("getSlot", [])

    def test_slot_lag(self):
        with FakeRpc(slot=1000) as a, FakeRpc(slot=993) as b:
            lag = bench.measure_lag([self.endpoint("a", a.url), self.endpoint("b", b.url)], 3, 1000)
        self.assertEqual((lag["a"]["median"], lag["b"]["median"], lag["b"]["max"]), (0, 7, 7))

    def test_rate_is_respected(self):
        with FakeRpc() as s:
            t0 = time.perf_counter()
            bench.measure_latency([self.endpoint("s", s.url)], SLOT, 11, 50, warmup=0)
            self.assertGreaterEqual(time.perf_counter() - t0, 0.2)


class Cli(unittest.TestCase):
    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = bench.main(list(argv))
            except SystemExit as e:
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_keys_are_sent_but_never_shown(self):
        with FakeRpc() as s, tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"K": "s3cret"}):
            js, md = os.path.join(d, "r.json"), os.path.join(d, "r.md")
            code, out, err = self.main("-e", f"a={s.url}/${{K}}?key=$K", "-H", "a=x-api-key: $K", "-m", "getSlot",
                                       "-n", "3", "--rate", "1000", "--json", js, "--markdown", md)
            with open(js) as f, open(md) as g:
                saved = f.read() + g.read()
        self.assertEqual(code, 0)
        self.assertIn(("getSlot", "/s3cret?key=s3cret", "s3cret"), s.seen)
        self.assertNotIn("s3cret", out + err + saved)
        self.assertEqual(len(json.loads(saved[:saved.rindex("}") + 1])["methods"]["getSlot"]["a"]["samples_ms"]), 3)

    def test_different_clusters_are_refused(self):
        with FakeRpc() as a, FakeRpc(genesis="other") as b:
            code, _, err = self.main("-e", f"a={a.url}", "-e", f"b={b.url}")
        self.assertEqual(code, 2)
        self.assertIn("different Solana cluster: b", err)

    def test_exit_code_1_when_a_method_never_works(self):
        with FakeRpc(fail_every=1, status=403) as s:
            code, out, _ = self.main("-e", f"a={s.url}", "-m", "getSlot", "-n", "2", "--rate", "1000")
        self.assertEqual(code, 1)
        self.assertIn("100.0% (HTTP 403 x2)", out)

    def test_rate_limiting_is_pointed_out(self):
        with FakeRpc(fail_every=3) as s:
            _, _, err = self.main("-e", f"a={s.url}", "-m", "getSlot", "-n", "6", "--rate", "1000")
        self.assertIn("Lower --rate", err)

    def test_bad_input(self):
        cases = {("-e", "https://x.example"): "looks like NAME=", ("-e", "a=ftp://x"): "not an http",
                 ("-e", "a=https://x/$NOT_SET_1"): "NOT_SET_1 is not set", ("-m", "getNothing"): "no built-in example",
                 ("-e", "a=http://x.example", "-H", "a=k: v"): "plain http", ("-H", "zz=k: v"): "unknown endpoint",
                 ("-n", "0"): "must be positive"}
        for argv, msg in cases.items():
            with self.subTest(argv):
                code, _, err = self.main(*argv)
                self.assertEqual(code, 2)
                self.assertIn(msg, err)

    def test_requests_file_and_no_sending(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "c.json")
            for method, ok in (("getBalance", True), ("sendTransaction", False), ("requestAirdrop", False)):
                with open(path, "w") as f:
                    json.dump([{"name": "mine", "method": method, "params": ["x"]}], f)
                if ok:
                    self.assertEqual(bench.load_calls("", path), {"mine": (method, ["x"])})
                else:
                    with self.assertRaisesRegex(ValueError, "not read-only"):
                        bench.load_calls("", path)

    def test_example_file_loads(self):
        self.assertTrue(bench.load_calls("", os.path.join(os.path.dirname(__file__), "..", "examples", "requests.json")))


if __name__ == "__main__":
    unittest.main()
