# Kirim

A tiny, Git-native API client that catches breaking changes — even when
the server returns 200 OK. Built in [Blood](https://blood-lang.org)
(0.0.24 pinned, pre-alpha). Design by Astra Pro; the interactive mockup
in `docs/Kirim-Design.html` is the official UX reference.

**Slice 0: CLI contract proof.** No GUI, no web/Wasm, no importer yet.
CLI-first per Astra High review R2 (90/100).

## Run

```bash
# build (Blood 0.0.24 toolchain)
blood pkg lock
blood check
blood test
blood build --release --opt 3 -o kirim

# fixture API + a request
python3 fixture_server.py 18231 &
./kirim run requests/get-club.toml --env demo
./kirim run requests/get-club.toml --env demo --format json
./kirim run requests/missing-club.toml --env demo   # expected 404 passes
KIRIM_API_TOKEN=fixture-secret-token ./kirim run requests/get-club-auth.toml --env demo
```

Output:

```text
Kirim · Get club
GET http://127.0.0.1:18231/v1/clubs/42
HTTP 200 · 3 ms

PASS  HTTP status  expected 200  received 200
PASS  /memberCount  expected number  received number

2 passed · 0 failed
```

Exit codes: `0` all checks pass · `1` assertion/contract failure ·
`2` execution/evaluation error (transport, invalid JSON, missing
variable/secret, body over the 2 MiB processing limit).

## Request format

Collections are plain directories of TOML files, one request per file:

```toml
# requests/get-club.toml
version = 1
name = "Get club"
method = "GET"
url = "{{baseUrl}}/v1/clubs/42"

[expect]
status = 200
# baseline = "contracts/get-club.json"   # optional contract comparison

[[expect.json]]
pointer = "/memberCount"   # JSON Pointer
type = "number"            # number|string|boolean|object|array|null
```

```toml
# environments/demo.toml
name = "Demo"

[variables]
baseUrl = "http://127.0.0.1:18231"
```

- `{{variable}}` substitution in URL, headers (`[headers]` table) and
  `body` (values may nest); a missing/cyclic reference is exit 2 and
  names the variable — expansion is cycle- and budget-bounded.
- Auth is a secret *reference*, never a value in the file:
  `[auth] type = "bearer"`, `secret = "KIRIM_API_TOKEN"` reads that
  environment variable; the value is redacted from every report field
  before encoding. Bearer auth requires HTTPS or loopback HTTP
  (`localhost` with an optional trailing dot, canonical `127.0.0.0/8`, or `[::1]`).
  Literal `Authorization` headers are rejected. Invalid auth exits 2 before
  sending; declared auth is never silently dropped.
- Strict v1 schema: unknown fields, wrong-typed `status`/`pointer`/
  `type`/`baseline`/auth, invalid JSON Pointers (bad `~` escape,
  non-canonical array index like `00`/`+0`), and empty/invalid
  baselines are config errors (exit 2) rejected before sending.
  Baseline preflight enforces the exact comparator limits (size
  ≤ 2 MiB, depth ≤ 64, duplicate keys) before transport.
  Contract keys are compared fully decoded (unicode escapes and
  literal backslashes included); comparison depth over 64 is
  incomplete (exit 2), not drift. A status-only check does not decode
  the body, so a non-UTF-8 body cannot fail it.
- Bounded everything (Sol R5): request/environment/baseline files are
  read with a hard cap of LIMIT+1 bytes (stat + bounded `read_at`),
  never fully loaded before the size check — a 300 MiB baseline is
  exit 2 pre-send. Response bodies are capped at LIMIT+1 bytes at
  transport. Stored diagnostics cap at 100 check results with exact
  `passed`/`failed`/`checks_total` totals and a `truncated` flag in
  the JSON report (128-field baseline × 10,000 empty objects =
  1,280,000 mismatches counted exactly, 100 stored); diagnostic
  fields and report strings are length-capped, contract comparison
  has a 4M node-visit budget, and config caps apply (≤1000
  `expect.json` checks, ≤256 headers, ≤1000 environment variables,
  pointer ≤4096 bytes). Redaction always runs before truncation, so
  a secret straddling a diagnostic/error cutoff cannot leak its
  prefix (Sol R6). Expanded headers have a cumulative 128 KiB budget
  (names + values after `{{variable}}` expansion; excess is exit 2
  pre-send), expanded URL ≤64 KiB, bearer secret ≤8 KiB, expanded
  body ≤1 MiB. Byte and work budgets are threaded into variable
  expansion itself (every append pre-checked, recursion gets only
  the remaining budget), so a nested alias chain aborts exit 2
  pre-send instead of trapping arena OOM (Sol R7). Redaction is
  decoded-span matching, not variant enumeration: candidate spans
  are decoded (percent-encoding any hex case, any subset of bytes
  encoded including unreserved, form + for space, JSON escapes
  incl. \uXXXX) and matched byte-wise against the secret, then the
  original span is redacted in every report field and transport
  diagnostic (Sol R7/R8). Report URLs are additionally redacted
  structurally: the entire query is omitted as `?***` (no keys or
  separators preserved), fragment and userinfo are replaced with
  `***`, auth or not, so a secret double-encoded inside a nested
  `return_to` callback URL — or after a `;` inside a query value,
  which key-preserving redaction printed as a key — is
  unrecoverable at any encoding depth; transport errors never
  echo the raw URL (Sol R9/R10). This applies to **every**
  free-text report field, not only the URL field: request `name`,
  `method`, check names (JSON pointers, contract paths built from
  baseline/response keys), `expected`/`actual`, and `error`
  diagnostics all pass the same redaction — URL-shaped substrings
  anywhere in the text get whole-query/fragment/userinfo omission
  (bare `?query`/`#fragment` tokens included), and base64,
  base64url, and hex encodings of the secret are redacted too, so
  a callback URL carrying the bearer in its query cannot leak via
  the request name or a check label (Sol R11). Enum/number fields
  (status, verdict, counts, totals flags) never echo input. Expansion errors are typed by kind, so a
  missing variable named `too large` is reported as missing, not
  as a byte-limit failure (Sol R8). Report semantics: `truncated` means stored `checks[]`
  omits diagnostics (cap 100) and totals may still be exact;
  `budget_exhausted: true` with `totals_exact: false` means the
  visit budget stopped counting and `passed`/`failed`/`checks_total`
  are lower bounds, not exact totals.
- Contract comparison (`baseline`): baseline JSON structure is the
  contract. Required fields must exist with the same JSON type; value
  changes and added fields pass; missing fields, type changes and
  non-nullable → null fail. Array element template is the first
  baseline element.
- The expected contract comes from the request/baseline files only —
  never derived from the actual response.
- `--format json` emits a deterministic structured report (no timings),
  byte-identical across repeats for identical inputs.

## Acceptance (slice 0, measured 2026-12-27)

`blood test`: 77/77 golden + regression fixtures pass (status/type
checks, nested + array pointers, contract identical/reordered/
value-change/added/missing/type-change/null/nested/array/empty,
invalid JSON and baseline, expansion, secret scrub, plus Sol R1
regressions: invalid pointers/types, empty baseline, decoded contract
keys, depth-incomplete, variable cycles, pre-encoding redaction, plus
Sol R2 regressions: early-error redaction, unicode pointers, empty
TOML keys, duplicate decoded JSON keys, status-only size limit,
expansion cap on final literal, plus Sol R3 regressions:
path=secret pre-secret redaction, sorted duplicate-key scan,
empty-key-alone, plus Sol R4 regressions: baseline depth/size
preflight matching comparator limits, indexed wide-baseline
comparison, plus Sol R5 regressions: bounded drift diagnostics with
exact totals, capped pointer checks, length-capped diagnostic
fields, bounded file reads, drift-total property test, plus Sol R6
regressions: secret straddling 512B/1024B cutoffs redacted
(property-tested at generated offsets), cumulative expanded-header
limit, typed transport-error classification, budget-exhausted
lower-bound totals, plus Sol R7 regressions: percent/form/JSON-
escaped secret scrubbing (property-tested with generated
reserved-char secrets), nested alias-chain expansion budget
(property-tested result never exceeds byte budget), plus Sol R8
regressions: mixed-case/unreserved percent-encoded secret scrubbed
(property-tested generated encodings), typed expansion-error kind,
plus Sol R9 regressions: query/fragment/userinfo structural
redaction, nested-encoding scrub (property-tested generated
nesting depth), plus Sol R10 regressions: whole-query omission
(property-tested secret anywhere in generated query)).

`python3 smoke.py` against the loopback fixture server: **98/98 pass**
(16 slice-0 acceptance + 20 Sol R1 + 6 Sol R2 + 8 Sol R3 + 5 Sol R4 + 6 Sol R5
+ 10 Sol R6 + 7 Sol R7 + 5 Sol R8 + 5 Sol R9 + 4 Sol R10 regression cases; 100k-key duplicate scan 0.08s, was ~21s quadratic;
duplicate/deep/oversize baselines rejected pre-transport with zero
requests sent; wide identical baseline compare 20k keys median
0.034s / 50k keys 0.067s end-to-end, was 7.0s / >25s quadratic)

| Case | Exit |
|---|---|
| 200 + memberCount number | 0 |
| expected 404, actual 404 | 0 |
| memberCount string / missing / null | 1 |
| expected 200, actual 500 | 1 |
| invalid JSON | 2 |
| body over 2 MiB limit | 2 |
| missing required variable | 2 |
| bearer auth pass, secret absent from output | 0 |
| bearer auth wrong secret | 1 |
| missing secret env var | 2 |
| baseline contract pass | 0 |
| baseline contract type drift | 1 |
| transport failure | 2 |
| JSON report identical ×10 | 0 |
| quote/short bearer redacted, JSON intact | 0/1 |
| malformed status/pointer/type/baseline/auth config | 2 |
| baseline unicode-escaped key match / backslash key | 0 / 1 |
| invalid pointer `00`/`+0`/`~2`/no-slash | 2 |
| variable self-reference / nested missing | 2 (named) |
| status-only non-UTF-8 body | 0 |
| contract depth > 64 incomplete | 2 |
| baseline depth > 64 or size > 2 MiB | 2 (pre-send, zero requests) |
| drift 128 fields × 10k empty objects | 1 (1,280,000 failed, 100 stored, truncated) |
| 300 MiB baseline / oversize request or env file | 2 (bounded read, pre-send) |
| secret straddling 512B/1024B report cutoffs | redacted, no prefix leak |
| 128 headers × 1 MiB env value (256 MiB cap) | 2 (cumulative limit, pre-send) |
| URL containing `bytes over`, transport fails | 2 (transport error, not size) |
| drift 128 fields × 32k empty objects | 1 (budget exhausted, totals lower bounds) |

Measurements (Linux x86_64, Blood 0.0.24, `--release --opt 3`, shared
machine — directional): binary **2,170,352 bytes**; startup
(`--version`, n=30) median **8.22 ms**, p95 **51.66 ms** (noisy host);
peak RSS **9,312 KiB** (`ru_maxrss`, `--version` run). Reproduce with
`python3 bench.py`.

## Limitations / next milestones

- HTTPS uses Blood 0.0.24 `pkg/http` and unaudited `pkg/tls`; native
  libcurl FFI transport is milestone 1.
- No desktop GUI (`pkg/ui` unproven for an editor), no web/Wasm parity
  yet (milestone 2: same golden fixtures through Wasm), no
  Postman/OpenAPI importer, no JS scripting (declarative checks only),
  no OAuth flow, no WebSocket/SSE, no collection runner yet.
- Blood is pre-alpha: compiler and packages are pinned; expect
  breaking changes between releases.

## License

MIT
