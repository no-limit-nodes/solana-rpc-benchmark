#!/usr/bin/env python3
"""Benchmark Solana RPC endpoints: latency percentiles, error rate and slot lag.

  python3 bench.py
  python3 bench.py -e a=https://rpc-a.example -e 'b=https://rpc-b.example/$B_KEY'
  python3 bench.py -e nln=https://rpc.mainnet.solana.nolimitnodes.com -H 'nln=x-api-key: $NLN_API_KEY'

Read-only. Standard library only (Python 3.9+). Keys never appear in the output.
"""
from __future__ import annotations

import argparse
import collections
import http.client
import json
import math
import os
import random
import re
import socket
import statistics
import sys
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

VERSION = "1.0.0"
PUBLIC = "https://api.mainnet.solana.com"
NLN = "https://rpc.mainnet.solana.nolimitnodes.com"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
WSOL = "So11111111111111111111111111111111111111112"
CONFIRMED = {"commitment": "confirmed"}
METHODS = {
    "getSlot": [CONFIRMED],
    "getLatestBlockhash": [CONFIRMED],
    "getAccountInfo": [USDC, {"encoding": "base64", **CONFIRMED}],
    "getMultipleAccounts": [[USDC, WSOL, TOKEN], {"encoding": "base64", **CONFIRMED}],
    "getSignaturesForAddress": [USDC, {"limit": 10, **CONFIRMED}],
    "getTokenSupply": [USDC, CONFIRMED],
    "getEpochInfo": [CONFIRMED],
    "getRecentPrioritizationFees": [[USDC]],
}
DEFAULT_METHODS = "getSlot,getAccountInfo"
MIN_P99 = 100  # below this many samples, p99 is only the slowest request


class CallError(Exception):
    """A failed call. str(e) is the short label it is counted under."""


def expand(text: str) -> str:
    """Fill in $VARS so that keys stay out of shell history. An unset variable is an error."""
    def value(m):
        name = m.group(1) or m.group(2)
        if not os.environ.get(name):
            raise ValueError(f"environment variable {name} is not set")
        return os.environ[name]
    return re.sub(r"\$(?:\{(\w+)\}|([A-Za-z_]\w*))", value, text)


class Endpoint:
    def __init__(self, name: str, url: str, headers: dict | None = None, timeout: float = 10):
        self.name, self.timeout, self.conn = name, timeout, None
        self.u = urllib.parse.urlsplit(url)
        if self.u.scheme not in ("http", "https") or not self.u.hostname:
            raise ValueError(f"{name}: not an http(s) URL")
        if headers and self.u.scheme == "http" and self.u.hostname not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError(f"{name}: refusing to send a header over plain http")
        self.path = (self.u.path or "/") + (f"?{self.u.query}" if self.u.query else "")
        self.headers = {"Content-Type": "application/json", "User-Agent": f"solana-rpc-benchmark/{VERSION}", **(headers or {})}

    @property
    def host(self) -> str:  # the only part of the URL that is ever printed
        return self.u.hostname

    def close(self) -> None:
        if self.conn:
            self.conn.close()
        self.conn = None

    def connect(self) -> float:
        """Open a new connection. Returns the milliseconds for DNS, TCP and TLS together."""
        self.close()
        cls = http.client.HTTPSConnection if self.u.scheme == "https" else http.client.HTTPConnection
        conn = cls(self.u.hostname, self.u.port, timeout=self.timeout)
        t0 = time.perf_counter()
        try:
            conn.connect()
        except socket.timeout:  # TimeoutError only from Python 3.10
            raise CallError("timeout") from None
        except OSError:
            raise CallError("connection") from None
        self.conn = conn
        return (time.perf_counter() - t0) * 1000

    def call(self, method: str, params: list) -> tuple:
        """(result, milliseconds) on a warm connection. Never retries: a retry would hide the failure."""
        if self.conn is None:
            self.connect()  # not part of the timing
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        t0 = time.perf_counter()
        try:
            self.conn.request("POST", self.path, body, self.headers)
            resp = self.conn.getresponse()
            raw = resp.read()
        except socket.timeout:
            self.close()
            raise CallError("timeout") from None
        except (OSError, http.client.HTTPException):
            self.close()
            raise CallError("connection") from None
        ms = (time.perf_counter() - t0) * 1000
        if resp.status != 200:
            raise CallError(f"HTTP {resp.status}")
        try:
            out = json.loads(raw)
        except ValueError:
            raise CallError("not JSON") from None
        if not isinstance(out, dict) or "result" not in out:
            err = out.get("error") if isinstance(out, dict) else None
            raise CallError(f"RPC {err.get('code')}" if isinstance(err, dict) else "bad reply")
        return out["result"], ms


# ---- statistics ----

def percentile(values: list, p: float) -> float:
    """Nearest-rank percentile."""
    s = sorted(values)
    return s[max(0, math.ceil(p / 100 * len(s)) - 1)]


def median_gap(fast: list, slow: list, rounds: int = 2000, seed: int = 1) -> tuple:
    """95% bootstrap interval for median(slow) - median(fast). If it includes 0, the gap may be noise."""
    rng = random.Random(seed)
    gaps = sorted(statistics.median(rng.choices(slow, k=len(slow))) - statistics.median(rng.choices(fast, k=len(fast)))
                  for _ in range(rounds))
    return gaps[int(rounds * 0.025)], gaps[int(rounds * 0.975) - 1]


def summarize(times: list, errors: collections.Counter) -> dict:
    total = len(times) + sum(errors.values())
    row = {"requests": total, "ok": len(times), "error_rate": sum(errors.values()) / total if total else 0.0,
           "errors": dict(errors)}
    if times:
        row.update(p50=percentile(times, 50), p95=percentile(times, 95), max=max(times),
                   p99=percentile(times, 99) if len(times) >= MIN_P99 else None)
    return row


def compare(times: dict) -> dict:
    """{endpoint: verdict} for one method. The fastest median is the reference."""
    usable = {n: t for n, t in times.items() if len(t) >= 10}
    if len(usable) < 2:
        return {}
    best = min(usable, key=lambda n: statistics.median(usable[n]))
    out = {best: "lowest p50"}
    for n, t in usable.items():
        if n != best:
            lo, hi = median_gap(usable[best], t)
            out[n] = f"+{lo:.0f} to +{hi:.0f} ms" if lo > 0 else "no clear difference"
    return out


# ---- measurements ----

def measure_connect(eps: list, n: int = 5) -> dict:
    """Median milliseconds to open a new connection, or None."""
    out = {}
    for ep in eps:
        times = []
        for _ in range(n):
            try:
                times.append(ep.connect())
            except CallError:
                pass
        out[ep.name] = statistics.median(times) if times else None
    return out


def measure_latency(eps: list, calls: dict, samples: int, rate: float, warmup: int = 3, progress=None) -> tuple:
    """One request at a time, endpoints in a new random order each round, so all of them see the same conditions."""
    times = {m: {ep.name: [] for ep in eps} for m in calls}
    errors = {m: {ep.name: collections.Counter() for ep in eps} for m in calls}
    rng, due = random.Random(), time.perf_counter()
    for i in range(-warmup, samples):
        for m, (method, params) in calls.items():
            time.sleep(max(0.0, due - time.perf_counter()))
            due = max(due, time.perf_counter()) + 1 / rate
            for ep in rng.sample(eps, len(eps)):
                try:
                    _, ms = ep.call(method, params)
                    if i >= 0:
                        times[m][ep.name].append(ms)
                except CallError as e:
                    if i >= 0:
                        errors[m][ep.name][str(e)] += 1
        if progress and i >= 0:
            progress(i + 1, samples)
    return times, errors


def measure_lag(eps: list, rounds: int, rate: float) -> dict:
    """Ask every endpoint for its slot at the same moment and count slots behind the highest answer."""
    behind = {ep.name: [] for ep in eps}

    def slot(ep):
        try:
            return ep.call("getSlot", [{"commitment": "processed"}])[0]
        except CallError:
            return None

    with ThreadPoolExecutor(len(eps)) as pool:
        for _ in range(rounds):
            slots = list(pool.map(slot, eps))
            seen = [s for s in slots if isinstance(s, int)]
            if len(seen) > 1:
                for ep, s in zip(eps, slots):
                    if isinstance(s, int):
                        behind[ep.name].append(max(seen) - s)
            time.sleep(1 / rate)
    return {n: {"median": statistics.median(b), "max": max(b), "rounds": len(b)} if b else None for n, b in behind.items()}


def same_cluster(eps: list) -> list:
    """Names of endpoints on a different cluster from the first one that answers."""
    seen = {}
    for ep in eps:
        try:
            seen[ep.name] = ep.call("getGenesisHash", [])[0]
        except CallError:
            pass
    first = next(iter(seen.values()), None)
    return [n for n, h in seen.items() if h != first]


# ---- input and output ----

def load_calls(names: str, path: str | None) -> dict:
    """{label: (method, params)}"""
    if path:
        with open(path, encoding="utf-8") as f:
            calls = {str(c.get("name", c["method"])): (c["method"], c.get("params", [])) for c in json.load(f)}
    else:
        wanted = [n.strip() for n in names.split(",") if n.strip()]
        unknown = [n for n in wanted if n not in METHODS]
        if unknown:
            raise ValueError(f"no built-in example for {', '.join(unknown)}. Use --requests FILE")
        calls = {n: (n, METHODS[n]) for n in wanted}
    for method, _ in calls.values():
        if method.startswith("send") or method == "requestAirdrop":
            raise ValueError(f"{method} is not read-only, so this tool will not call it")
    if not calls:
        raise ValueError("no methods to test")
    return calls


def load_endpoints(specs: list, header_specs: list, timeout: float) -> list:
    headers = collections.defaultdict(dict)
    for spec in header_specs:
        name, eq, rest = spec.partition("=")
        key, colon, value = rest.partition(":")
        if not (eq and colon):
            raise ValueError("a header looks like NAME=Header: value")
        headers[name][key.strip()] = expand(value.strip())
    if not specs:
        specs = [f"public={PUBLIC}"]
        if os.environ.get("NLN_API_KEY"):
            specs.append(f"nolimitnodes={NLN}")
            headers["nolimitnodes"]["x-api-key"] = os.environ["NLN_API_KEY"]
    eps = []
    for spec in specs:
        name, eq, url = spec.partition("=")
        if not eq or "://" in name:
            raise ValueError("an endpoint looks like NAME=https://...")
        eps.append(Endpoint(name, expand(url), headers.pop(name, None), timeout))
    if headers:
        raise ValueError(f"header given for unknown endpoint: {', '.join(headers)}")
    if len({ep.name for ep in eps}) != len(eps):
        raise ValueError("endpoint names must be unique")
    return eps


def num(x, unit="") -> str:
    return "-" if x is None else f"{x:.0f}{unit}"


def tables(report: dict) -> list:
    """[(title, header, rows)]"""
    out = [("Endpoints", ["endpoint", "host", "new connection", "slots behind (median / max)"],
            [[n, e["host"], num(e["connect_ms"], " ms"),
              f"{e['slot_lag']['median']:.0f} / {e['slot_lag']['max']}" if e["slot_lag"] else "-"]
             for n, e in report["endpoints"].items()])]
    for m, rows in report["methods"].items():
        out.append((m, ["endpoint", "p50", "p95", "p99", "max", "errors", "p50 compared"],
                    [[n, *(num(r.get(k), " ms") for k in ("p50", "p95", "p99", "max")),
                      f"{r['error_rate']:.1%}" + (f" ({', '.join(f'{k} x{v}' for k, v in r['errors'].items())})" if r["errors"] else ""),
                      r.get("verdict", "-")] for n, r in rows.items()]))
    return out


def as_text(report: dict) -> str:
    lines = []
    for title, head, rows in tables(report):
        widths = [max(len(str(r[i])) for r in [head, *rows]) for i in range(len(head))]
        lines += [title] + ["  " + "  ".join(str(c).ljust(w) for c, w in zip(r, widths)).rstrip() for r in [head, *rows]] + [""]
    return "\n".join(lines)


def as_markdown(report: dict) -> str:
    lines = [f"Measured {report['started']} with {report['samples']} samples per method"
             + (f", from {report['location']}" if report["location"] else "") + ".", ""]
    for title, head, rows in tables(report):
        lines += [f"**{title}**", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
        lines += ["| " + " | ".join(str(c).replace("|", "\\|") for c in r) + " |" for r in rows] + [""]
    return "\n".join(lines)


def run(eps: list, calls: dict, samples: int, rate: float, lag_rounds: int, location: str = "", progress=None) -> dict:
    started = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())
    connect = measure_connect(eps)
    times, errors = measure_latency(eps, calls, samples, rate, progress=progress)
    lag = measure_lag(eps, lag_rounds, rate) if len(eps) > 1 and lag_rounds else {}
    methods = {}
    for m in calls:
        verdicts = compare(times[m])
        methods[m] = {ep.name: {**summarize(times[m][ep.name], errors[m][ep.name]),
                                **({"verdict": verdicts[ep.name]} if ep.name in verdicts else {}),
                                "samples_ms": [round(t, 2) for t in times[m][ep.name]]} for ep in eps}
    for ep in eps:
        ep.close()
    return {"version": VERSION, "started": started, "location": location, "samples": samples, "rate": rate,
            "endpoints": {ep.name: {"host": ep.host, "connect_ms": connect[ep.name], "slot_lag": lag.get(ep.name)} for ep in eps},
            "methods": methods}


def main(argv: list | None = None) -> int:
    p = argparse.ArgumentParser(description="Benchmark Solana RPC endpoints: latency percentiles, error rate and slot lag.")
    p.add_argument("-e", "--endpoint", action="append", default=[], metavar="NAME=URL", help="repeat for each endpoint; $VARS are filled in")
    p.add_argument("-H", "--header", action="append", default=[], metavar="'NAME=Key: value'", help="header for one endpoint; $VARS are filled in")
    p.add_argument("-m", "--methods", default=DEFAULT_METHODS, help=f"comma-separated, from: {', '.join(METHODS)}")
    p.add_argument("-r", "--requests", metavar="FILE", help="JSON list of your own calls: [{name, method, params}]")
    p.add_argument("-n", "--samples", type=int, default=100, help="samples per method and endpoint (default 100)")
    p.add_argument("--rate", type=float, default=3, help="most requests per second sent to each endpoint (default 3)")
    p.add_argument("--lag-rounds", type=int, default=20, help="slot lag rounds, 0 to skip (default 20)")
    p.add_argument("--timeout", type=float, default=10, help="seconds (default 10)")
    p.add_argument("--location", default="", help="where you ran it, for the report, such as Frankfurt")
    p.add_argument("--json", metavar="FILE", help="save every sample")
    p.add_argument("--markdown", metavar="FILE", help="save a table you can share")
    a = p.parse_args(argv)
    try:
        if a.samples < 1 or a.rate <= 0 or a.lag_rounds < 0 or a.timeout <= 0:
            raise ValueError("--samples, --rate and --timeout must be positive")
        eps, calls = load_endpoints(a.endpoint, a.header, a.timeout), load_calls(a.methods, a.requests)
    except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
        p.error(str(e))
    other = same_cluster(eps)
    if other:
        p.error(f"on a different Solana cluster: {', '.join(other)}")

    def progress(i, n):
        if sys.stderr.isatty():
            print(f"\r{i}/{n} rounds", end="" if i < n else "\n", file=sys.stderr, flush=True)

    print(f"{len(eps)} endpoint(s), {len(calls)} method(s), {a.samples} samples each: "
          f"about {a.samples * len(calls) / a.rate:.0f} s or more\n", file=sys.stderr)
    report = run(eps, calls, a.samples, a.rate, a.lag_rounds, a.location, progress)
    print(as_text(report))
    if any("HTTP 429" in r["errors"] for rows in report["methods"].values() for r in rows.values()):
        print("Some calls were rate limited (HTTP 429). Lower --rate, or use a plan that allows this rate.", file=sys.stderr)
    for path, text in ((a.json, json.dumps(report, indent=1)), (a.markdown, as_markdown(report))):
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(text + "\n")
    return 0 if all(r["ok"] for rows in report["methods"].values() for r in rows.values()) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
