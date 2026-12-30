<h1 align="center">Solana RPC Benchmark: Compare Latency, Errors and Slot Lag Across Endpoints</h1>

<p align="center">
  <b>Find out which Solana RPC is fastest from your own server, and whether the difference is real.</b><br>
  <sub>One Python file with no dependencies. Works with any Solana RPC. Built by <a href="https://nolimitnodes.com">NoLimitNodes</a>.</sub>
</p>

<p align="center">
  <a href="https://github.com/no-limit-nodes/solana-rpc-benchmark/actions/workflows/test.yml"><img alt="Tests" src="https://github.com/no-limit-nodes/solana-rpc-benchmark/actions/workflows/test.yml/badge.svg"></a>
  <a href="./LICENSE"><img alt="MIT License" src="https://img.shields.io/badge/license-MIT-lightgrey?style=flat-square"></a>
  <a href="#quickstart"><img alt="Python 3.9+" src="https://img.shields.io/badge/python-3.9%2B-blue?style=flat-square"></a>
  <a href="#quickstart"><img alt="No dependencies" src="https://img.shields.io/badge/dependencies-none-green?style=flat-square"></a>
  <a href="https://nolimitnodes.com"><img alt="Powered by NoLimitNodes" src="https://img.shields.io/badge/powered%20by-NoLimitNodes-FBDE00?style=flat-square&labelColor=000000"></a>
</p>

<p align="center">
  <a href="#quickstart">Quickstart</a> ·
  <a href="#read-the-results">Read the results</a> ·
  <a href="#test-your-own-calls">Your own calls</a> ·
  <a href="#how-it-measures">How it measures</a> ·
  <a href="#limits">Limits</a> ·
  <a href="#faq">FAQ</a>
</p>

---

> [!NOTE]
> NoLimitNodes sells Solana RPC, so don't take our word for any result. This repo publishes no ranking. Run it yourself, from the machine that will make the calls.

## Quickstart

```bash
git clone https://github.com/no-limit-nodes/solana-rpc-benchmark
cd solana-rpc-benchmark

# Try it on the public endpoint (about a minute)
python3 bench.py

# Compare two endpoints
export A_KEY="..." NLN_API_KEY="..."
python3 bench.py \
  -e 'current=https://rpc.example.com/?api-key=$A_KEY' \
  -e nln=https://rpc.mainnet.solana.nolimitnodes.com -H 'nln=x-api-key: $NLN_API_KEY'
```

Keep the single quotes. The tool fills in `$A_KEY` itself, so the key stays out of your shell history. Reports show only the endpoint's name and host, never its path, query or headers.

Two public endpoints, measured on 29 December 2026 (hosts removed):

```
Endpoints
  endpoint  new connection  slots behind (median / max)
  a         101 ms          1 / 3
  b         36 ms           0 / 0

getSlot
  endpoint  p50     p95     p99     max     errors  p50 compared
  a         45 ms   57 ms   103 ms  108 ms  0.0%    lowest p50
  b         134 ms  153 ms  199 ms  346 ms  0.0%    +87 to +89 ms
```

Endpoint `a` answers faster, but `b` is slightly ahead on slots. That is why one latency number is not enough.

## Read the results

| Column | Meaning |
|---|---|
| `p50`, `p95`, `p99` | Half, 95% and 99% of successful calls were at least this fast. `p99` needs 100 successful calls, otherwise it shows `-` |
| `max` | The slowest successful call |
| `errors` | Failed calls, by type. They are counted here and left out of the latency columns |
| `p50 compared` | How much slower the median is than the best one, as a 95% interval. `no clear difference` means the gap could be noise |
| `new connection` | Median time for DNS, TCP and TLS. You pay this once if your client keeps connections open |
| `slots behind` | How far the endpoint trails the freshest answer. A slot is about 200 ms |

Look at `errors` first. An endpoint that rejects half your calls can still show a good `p50` on the rest.

## Options

| Option | Default | What it does |
|---|---|---|
| `-e NAME=URL` | public endpoint | An endpoint to test. Repeat for more |
| `-H 'NAME=Key: value'` | none | A header for one endpoint |
| `-m` | `getSlot,getAccountInfo` | Methods to test. `--help` lists the built-in ones |
| `-r FILE` | none | Your own calls, from a JSON file |
| `-n` | 100 | Samples per method and endpoint |
| `--rate` | 3 | Most requests per second sent to each endpoint |
| `--lag-rounds` | 20 | Slot checks, or 0 to skip |
| `--location` | none | A label for the report, such as `Frankfurt` |
| `--json FILE`, `--markdown FILE` | none | Save every sample, or a table you can share |

If `NLN_API_KEY` is set and you give no `-e`, NoLimitNodes is tested beside the public endpoint. The exit code is 1 if any method never succeeded on an endpoint, and 2 for bad input.

## Test your own calls

Generic methods say little about a heavy query. Put the calls your app makes in a file like [`examples/requests.json`](./examples/requests.json):

```json
[{ "name": "pool state", "method": "getAccountInfo", "params": ["<address>", { "encoding": "base64" }] }]
```

```bash
python3 bench.py -r examples/requests.json -n 200
```

Methods that send transactions or request airdrops are refused.

## How it measures

- **Same conditions for everyone.** Each round calls every endpoint, in a new random order, so a slow minute on your network affects them all.
- **Warm connections.** Requests reuse one connection, as a production client should. Connection time is reported separately, and three warm-up rounds are thrown away.
- **Whole response.** The clock stops when the last byte arrives.
- **No hidden retries.** A retry would hide a failure, so each failed call counts as an error.
- **Slot lag at the same moment.** Every endpoint is asked for its `processed` slot in parallel, and compared with the highest answer.

## Get a result you can trust

1. Run it where your app runs. Your laptop's distance from the server can outweigh everything else.
2. Use `-n 1000` when p99 matters. With 100 samples, p99 is close to the single slowest call.
3. Repeat at different times of day, including busy market hours.
4. Stay under your plan's rate limit. If you see `HTTP 429`, lower `--rate`.

## Limits

- Requests go one at a time, so this is not a load test. It does not show how an endpoint behaves at hundreds of requests per second.
- It covers HTTP JSON-RPC only, not WebSocket, gRPC or transaction landing.
- A response cached by the provider counts like any other.
- Slot lag includes a little network delay, so a difference of one slot is not meaningful by itself.

## Run the tests

```bash
python3 -m unittest discover -s tests   # 16 tests, offline
```

## FAQ

<details>
<summary><b>What is a good Solana RPC latency?</b></summary>

It depends mostly on distance. From the same region, simple reads usually take a few milliseconds to a few tens of milliseconds, and from another continent often more than 100 ms. Compare endpoints from one machine instead of aiming for a fixed number.
</details>

<details>
<summary><b>Why does my p99 show a dash?</b></summary>

Fewer than 100 calls succeeded. Raise `-n`, or fix the errors first.
</details>

<details>
<summary><b>Will this use up my RPC credits?</b></summary>

Each endpoint gets about 100 calls per method, plus a few dozen for warm-up and slot checks. On a plan that bills by credit, these count as normal calls.
</details>

<details>
<summary><b>Can I use it on devnet?</b></summary>

Yes. Pass devnet URLs with `-e`. The built-in account examples are mainnet addresses, so use `-m getSlot,getLatestBlockhash` or your own calls. All endpoints must be on the same cluster.
</details>

## Learn more

- [How to measure Solana RPC latency](https://nolimitnodes.com/blog/solana-rpc-latency)
- [RPC provider evaluation workbook](https://nolimitnodes.com/academy/solana-rpc-provider-evaluation-workbook)
- [How many requests per second do you need?](https://nolimitnodes.com/blog/solana-rpc-sizing-how-many-rps-do-you-need)
- [solana-rpc-endpoints](https://github.com/no-limit-nodes/solana-rpc-endpoints): free endpoints, tested
- [helius-rpc-alternative](https://github.com/no-limit-nodes/helius-rpc-alternative): check that two endpoints give the same answers

## Contributing

Issues and pull requests are welcome. Add a test for each change.

## License

[MIT](./LICENSE)

## Related repositories

More open-source tools from NoLimitNodes:

- [solana-rpc-endpoints](https://github.com/no-limit-nodes/solana-rpc-endpoints): Free Solana RPC endpoints, tested for latency, slot lag and method support
- [solana-rpc-snippets](https://github.com/no-limit-nodes/solana-rpc-snippets): Copy-paste Solana RPC API snippets in curl, TypeScript, JavaScript and Python
- [helius-rpc-alternative](https://github.com/no-limit-nodes/helius-rpc-alternative): Migration kit for moving a codebase to another Solana RPC endpoint
- [send-solana-transactions-that-land](https://github.com/no-limit-nodes/send-solana-transactions-that-land): Send Solana transactions with the right blockhash, compute limit and priority fee
- [solana-priority-fee-api](https://github.com/no-limit-nodes/solana-priority-fee-api): Live Solana priority fee and tip estimates
- [solana-token-holders](https://github.com/no-limit-nodes/solana-token-holders): Get every holder of an SPL or Token-2022 token with one RPC call
- [rpcx-examples](https://github.com/no-limit-nodes/rpcx-examples): Custom read-only Solana RPC methods for many wallets in one call

See [all NoLimitNodes repositories](https://github.com/no-limit-nodes).

---

<p align="center">
  <b>Flat-price Solana RPC, WebSocket and gRPC.</b><br>
  <a href="https://nolimitnodes.com/products/rpc-nodes">Get a NoLimitNodes endpoint and benchmark it →</a>
</p>
