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
  `body`; a missing required variable is exit 2 and names the variable.
- Auth is a secret *reference*, never a value in the file:
  `[auth] type = "bearer"`, `secret = "KIRIM_API_TOKEN"` reads that
  environment variable; the value is scrubbed from all output.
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

`blood test`: 26/26 golden evaluator fixtures pass (status/type checks,
nested + array pointers, contract identical/reordered/value-change/
added/missing/type-change/null/nested/array/empty, invalid JSON and
baseline, substitution, secret scrub).

`python3 smoke.py` against the loopback fixture server: **16/16 pass**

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

Measurements (Linux x86_64, Blood 0.0.24, `--release --opt 3`, shared
machine — directional): binary **2,170,352 bytes**; startup
(`--version`, n=30) median **8.22 ms**, p95 **51.66 ms** (noisy host);
peak RSS **9,312 KiB** (`ru_maxrss`, `--version` run). Reproduce with
`python3 bench.py`.

## Limitations / next milestones

- Transport is Blood `pkg/http` client; its TLS is unaudited. Native
  libcurl FFI transport is milestone 1. Loopback HTTP is allowed in
  this spike build (`allow_http`/`allow_private_ips`).
- No desktop GUI (`pkg/ui` unproven for an editor), no web/Wasm parity
  yet (milestone 2: same golden fixtures through Wasm), no
  Postman/OpenAPI importer, no JS scripting (declarative checks only),
  no OAuth flow, no WebSocket/SSE, no collection runner yet.
- Blood is pre-alpha: compiler and packages are pinned; expect
  breaking changes between releases.

## License

MIT
