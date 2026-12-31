#!/usr/bin/env python3
"""Kirim slice 0 acceptance smoke: fixture server + CLI exit-code matrix."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer

import fixture_server

ROOT = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(ROOT, "kirim")
SECRET = "fixture-secret-token-do-not-print"
results = []


def run(args, env_extra=None):
    env = dict(os.environ)
    env.pop("KIRIM_API_TOKEN", None)
    if env_extra:
        env.update(env_extra)
    try:
        p = subprocess.run([BIN] + args, capture_output=True, text=True, cwd=ROOT, env=env,
                           timeout=10)
    except subprocess.TimeoutExpired:
        return -99, "", "TIMEOUT"
    return p.returncode, p.stdout, p.stderr


def case(name, args, want_code, env_extra=None, want_in_stdout=None, forbid_in_output=None):
    code, out, err = run(args, env_extra)
    ok = code == want_code
    if want_in_stdout and want_in_stdout not in out:
        ok = False
    if forbid_in_output and (forbid_in_output in out or forbid_in_output in err):
        ok = False
    results.append((name, want_code, code, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}: exit {code} (want {want_code})")
    if not ok:
        print("  stdout:", out.strip()[:400])
        print("  stderr:", err.strip()[:400])
    return code, out, err


def variant(tmp, name, url_path, status=200, extra_expect=""):
    path = os.path.join(tmp, name + ".toml")
    with open(path, "w") as f:
        f.write(
            f'version = 1\nname = "{name}"\nmethod = "GET"\n'
            f'url = "{{{{baseUrl}}}}{url_path}"\n\n[expect]\nstatus = {status}\n'
            f'{extra_expect}'
            '[[expect.json]]\npointer = "/memberCount"\ntype = "number"\n'
        )
    return path


def secret_absent(parsed, secret, *raws):
    """Secret must not appear in any parsed string value or raw output.
    (json.dumps(parsed) re-escapes quotes, so it cannot prove this.)"""
    if any(secret in r for r in raws):
        return False
    stack = [parsed]
    while stack:
        node = stack.pop()
        if isinstance(node, str):
            if secret in node:
                return False
        elif isinstance(node, dict):
            stack.extend(node.keys()); stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return True


def auth_transport_cases(raw_req, loopback_hits):
    # Read the local IPv4 route without sending a packet. Bind a second fixture
    # only to that address on an ephemeral port; keep the main fixture loopback-only.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.connect(("192.0.2.1", 9))
        host = probe.getsockname()[0]
    auth = '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n'
    env = {"KIRIM_API_TOKEN": SECRET}

    def request(name, url, status, *sections):
        return raw_req(name, f'version = 1\nname = "{name}"\nmethod = "GET"\nurl = "{url}"\n'
                       f'\n[expect]\nstatus = {status}\n\n' + "\n".join(sections))

    def check(name, code, want, before, after, delta, output_ok=True):
        ok = code == want and after - before == delta and output_ok
        results.append((name, want, code, ok))
        print(f"{'PASS' if ok else 'FAIL'}  {name}: exit {code} (want {want}), "
              f"hits {before}->{after} (want +{delta}), output ok={output_ok}")

    def blocked(name, path, fmt, hits, reason, *secrets):
        before = hits()
        code, out, err = run(["run", path, "--format", fmt], env)
        after = hits()
        try:
            parsed = json.loads(out) if fmt == "json" else out
            output_ok = reason in out and all(secret_absent(parsed, s, out, err) for s in secrets)
        except ValueError:
            output_ok = False
        check(name, code, 2, before, after, 0, output_ok)

    # The same endpoint must answer the CLI's unauthenticated request. The old
    # CLI then sends an authenticated request here and would get 200, not exit 2.
    fixture_server.TOKEN = SECRET
    with ThreadingHTTPServer((host, 0), fixture_server.Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = f"http://{host}:{server.server_port}"
            url = base + "/v1/clubs/auth"
            hits = lambda: fixture_server.HITS["n"]
            control = request("non-loopback-control", url, 401)
            before = hits()
            code, _, _ = run(["run", control])
            check("unauthenticated non-loopback HTTP reaches fixture", code, 0, before, hits(), 1)
            path = request("non-loopback-bearer", url, 200, auth)
            for fmt in ("text", "json"):
                blocked(f"non-loopback HTTP bearer refused ({fmt})", path, fmt, hits,
                        "bearer auth requires HTTPS or loopback HTTP", SECRET)
        finally:
            server.shutdown()
            thread.join()

    localhost = request("loopback-localhost", "HTTP://LoCaLhOsT.:18231/v1/clubs/auth", 200, auth)
    before = loopback_hits()
    code, out, err = run(["run", localhost], env)
    check("localhost. HTTP bearer reaches loopback fixture", code, 0, before, loopback_hits(),
          1, secret_absent(out, SECRET, out, err))

    url = "http://127.0.0.1:18231/v1/clubs/auth"
    for name, header, sections, fmt in (
        ("standalone", "Authorization", (), "text"),
        ("with-auth", "aUtHoRiZaTiOn", (auth,), "json"),
    ):
        literal = f"literal-{name}-do-not-print"
        path = request(f"literal-auth-{name}", url, 200, *sections,
                       f'[headers]\n{header} = "Bearer {literal}"\n')
        blocked(f"literal Authorization refused ({name})", path, fmt, loopback_hits,
                "Authorization headers are not allowed", SECRET, literal)


def main():
    server = subprocess.Popen(
        [sys.executable, os.path.join(ROOT, "fixture_server.py"), "18231"],
        env={**os.environ, "KIRIM_FIXTURE_TOKEN": SECRET},
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        time.sleep(0.7)
        with tempfile.TemporaryDirectory() as tmp:
            # env file lives under collection root = parent of requests/;
            # variant files sit in tmp, so point --env via a requests/ shim.
            os.makedirs(os.path.join(tmp, "requests"))
            os.makedirs(os.path.join(tmp, "environments"))
            os.makedirs(os.path.join(tmp, "contracts"))
            with open(os.path.join(tmp, "contracts", "get-club.json"), "w") as f:
                f.write('{"id": 42, "name": "Garuda", "memberCount": 18}')
            with open(os.path.join(tmp, "environments", "demo.toml"), "w") as f:
                f.write('name = "Demo"\n\n[variables]\nbaseUrl = "http://127.0.0.1:18231"\n')

            def v(name, url_path, status=200, extra=""):
                return variant(os.path.join(tmp, "requests"), name, url_path, status, extra)

            case("200+number pass", ["run", "requests/get-club.toml", "--env", "demo"], 0,
                 want_in_stdout="2 passed")
            case("expected404 actual404 pass", ["run", "requests/missing-club.toml", "--env", "demo"], 0)
            case("string memberCount fail", ["run", v("string", "/v1/clubs/string-count"), "--env", "demo"], 1,
                 want_in_stdout="FAIL  /memberCount")
            case("missing memberCount fail", ["run", v("missing", "/v1/clubs/missing-count"), "--env", "demo"], 1)
            case("null memberCount fail", ["run", v("null", "/v1/clubs/null-count"), "--env", "demo"], 1)
            case("expected200 actual500 fail", ["run", v("five", "/v1/clubs/500"), "--env", "demo"], 1)
            case("invalid JSON error", ["run", v("bad", "/v1/clubs/bad-json"), "--env", "demo"], 2,
                 want_in_stdout="not valid JSON")
            case("over-limit body error", ["run", v("big", "/v1/clubs/big"), "--env", "demo"], 2,
                 want_in_stdout="exceeds processing limit")
            case("missing variable error", ["run", "requests/get-club.toml"], 2,
                 want_in_stdout="missing required variable: baseUrl")
            case("auth pass + secret redacted",
                 ["run", "requests/get-club-auth.toml", "--env", "demo"], 0,
                 env_extra={"KIRIM_API_TOKEN": SECRET}, forbid_in_output=SECRET)
            case("auth wrong secret fails status",
                 ["run", "requests/get-club-auth.toml", "--env", "demo"], 1,
                 env_extra={"KIRIM_API_TOKEN": "wrong-token-value"},
                 forbid_in_output="wrong-token-value")
            case("auth missing secret env error",
                 ["run", "requests/get-club-auth.toml", "--env", "demo"], 2,
                 want_in_stdout="missing secret environment variable")
            case("baseline contract pass",
                 ["run", "requests/get-club-contract.toml", "--env", "demo"], 0,
                 want_in_stdout="PASS  contract")
            case("baseline contract type drift fail",
                 ["run", v("drift", "/v1/clubs/string-count", extra='baseline = "contracts/get-club.json"\n'),
                  "--env", "demo"], 1, want_in_stdout="FAIL  contract /memberCount")

            # transport failure: nothing listening on 18239
            dead = os.path.join(tmp, "requests", "dead.toml")
            with open(dead, "w") as f:
                f.write('version = 1\nname = "dead"\nmethod = "GET"\n'
                        'url = "http://127.0.0.1:18239/v1/clubs/42"\n\n[expect]\nstatus = 200\n')
            case("transport fail error", ["run", dead], 2, want_in_stdout="transport error")

            # --- Sol R1 regressions (56/100 HOLD) ---
            def raw_req(name, text):
                path = os.path.join(tmp, "requests", name + ".toml")
                with open(path, "w") as f:
                    f.write(text)
                return path

            def req(name, url_path, expect):
                return raw_req(name, 'version = 1\nname = "%s"\nmethod = "GET"\n'
                                     'url = "{{baseUrl}}%s"\n\n%s' % (name, url_path, expect))

            # P1 redaction before encoding: quote bearer must not leak into
            # parsed JSON; bearer "0" must not corrupt the report.
            quote_secret = 'tok"en-with-quote'
            code, out, err = run(["run", "requests/get-club-auth.toml", "--env", "demo",
                                  "--format", "json"],
                                 {"KIRIM_API_TOKEN": quote_secret})
            try:
                parsed_q = json.loads(out)
                q_ok = secret_absent(parsed_q, quote_secret, out, err)
            except Exception:
                q_ok = False
            results.append(("quote bearer redacted in json", 1, code, q_ok and code == 1))
            print(f"{'PASS' if q_ok and code == 1 else 'FAIL'}  quote bearer redacted in json: exit {code}")

            # secret value also embedded in a report field (request name):
            # post-serialization scrub misses the escaped quote form.
            named = raw_req("quotename", 'version = 1\nname = "tok\\"en-with-quote"\n'
                                         'method = "GET"\nurl = "{{baseUrl}}/v1/clubs/auth"\n\n'
                                         '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n'
                                         '[expect]\nstatus = 401\n')
            code, out, err = run(["run", named, "--env", "demo", "--format", "json"],
                                 {"KIRIM_API_TOKEN": quote_secret})
            try:
                parsed_n = json.loads(out)
                n_ok = secret_absent(parsed_n, quote_secret, out, err)
            except Exception:
                n_ok = False
            results.append(("quote bearer in name field redacted", 0, code, n_ok and code == 0))
            print(f"{'PASS' if n_ok and code == 0 else 'FAIL'}  quote bearer in name field redacted: exit {code}")

            auth401 = raw_req("auth401", 'version = 1\nname = "auth401"\nmethod = "GET"\n'
                                         'url = "{{baseUrl}}/v1/clubs/auth"\n\n[auth]\n'
                                         'type = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n'
                                         '[expect]\nstatus = 401\n')
            code, out, err = run(["run", auth401, "--env", "demo", "--format", "json"],
                                 {"KIRIM_API_TOKEN": "0"})
            try:
                parsed_z = json.loads(out)
                z_ok = parsed_z.get("status") == 401 and parsed_z.get("exit_code") == 0
            except Exception:
                z_ok = False
            results.append(("bearer 0 json intact", 0, code, z_ok and code == 0))
            print(f"{'PASS' if z_ok and code == 0 else 'FAIL'}  bearer 0 json intact: exit {code}")

            # P2 invalid config must exit 2, never silently drop checks/auth
            case("status string config error",
                 ["run", req("statusstr", "/v1/clubs/500", '[expect]\nstatus = "200"\n'),
                  "--env", "demo"], 2, want_in_stdout="expect.status")
            case("json check missing pointer config error",
                 ["run", req("noptr", "/v1/clubs/42",
                             '[expect]\nstatus = 200\n\n[[expect.json]]\ntype = "number"\n'),
                  "--env", "demo"], 2, want_in_stdout="pointer")
            case("json check missing type config error",
                 ["run", req("notype", "/v1/clubs/42",
                             '[expect]\nstatus = 200\n\n[[expect.json]]\npointer = "/memberCount"\n'),
                  "--env", "demo"], 2, want_in_stdout="type")
            with open(os.path.join(tmp, "contracts", "empty.json"), "w") as f:
                f.write("")
            case("zero-byte baseline config error",
                 ["run", req("emptybase", "/v1/clubs/42",
                             '[expect]\nstatus = 200\nbaseline = "contracts/empty.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="baseline")
            case("auth type non-string config error",
                 ["run", raw_req("authnum", 'version = 1\nname = "authnum"\nmethod = "GET"\n'
                                            'url = "{{baseUrl}}/v1/clubs/auth"\n\n[auth]\n'
                                            'type = 123\nsecret = "KIRIM_API_TOKEN"\n\n'
                                            '[expect]\nstatus = 200\n'),
                  "--env", "demo"], 2, want_in_stdout="auth.type",
                 env_extra={"KIRIM_API_TOKEN": SECRET})
            case("auth missing secret name config error",
                 ["run", raw_req("authnosecret", 'version = 1\nname = "authnosecret"\nmethod = "GET"\n'
                                                 'url = "{{baseUrl}}/v1/clubs/auth"\n\n[auth]\n'
                                                 'type = "bearer"\n\n[expect]\nstatus = 200\n'),
                  "--env", "demo"], 2, want_in_stdout="auth.secret")

            # P2 baseline decoded keys
            with open(os.path.join(tmp, "contracts", "unicode.json"), "w") as f:
                f.write('{"member\\u0043ount": 18}')
            case("baseline unicode-escaped key matches",
                 ["run", req("unicodekey", "/v1/clubs/42",
                             '[expect]\nstatus = 200\nbaseline = "contracts/unicode.json"\n'),
                  "--env", "demo"], 0)
            with open(os.path.join(tmp, "contracts", "backslash.json"), "w") as f:
                f.write('{"a\\\\b": 18}')
            case("baseline literal backslash key missing fails",
                 ["run", req("backslashkey", "/v1/clubs/42",
                             '[expect]\nstatus = 200\nbaseline = "contracts/backslash.json"\n'),
                  "--env", "demo"], 1)

            # P2 invalid JSON Pointers rejected
            for label, pointer in [("leading-zero index", "/clubs/00/name"),
                                   ("plus index", "/clubs/+0/name"),
                                   ("bad tilde escape", "/foo~2"),
                                   ("no leading slash", "memberCount")]:
                case(f"invalid pointer {label} config error",
                     ["run", req("ptr" + label.split()[0], "/v1/clubs/list",
                                 '[expect]\nstatus = 200\n\n[[expect.json]]\n'
                                 f'pointer = "{pointer}"\ntype = "number"\n'),
                      "--env", "demo"], 2, want_in_stdout="pointer")

            # P2 variable expansion: cycle bounded + nested missing named
            with open(os.path.join(tmp, "environments", "self.toml"), "w") as f:
                f.write('name = "Self"\n\n[variables]\nbaseUrl = "{{baseUrl}}"\n')
            shutil_req = os.path.join(tmp, "requests", "selfref.toml")
            with open(shutil_req, "w") as f:
                f.write('version = 1\nname = "selfref"\nmethod = "GET"\n'
                        'url = "{{baseUrl}}/v1/clubs/42"\n\n[expect]\nstatus = 200\n')
            case("self-reference variable error not hang",
                 ["run", shutil_req, "--env", "self"], 2, want_in_stdout="baseUrl")
            with open(os.path.join(tmp, "environments", "nested.toml"), "w") as f:
                f.write('name = "Nested"\n\n[variables]\nbaseUrl = "{{missingHost}}/x"\n')
            case("nested missing variable named",
                 ["run", shutil_req, "--env", "nested"], 2,
                 want_in_stdout="missingHost")

            # P2 status-only ignores non-UTF-8 body; json check still errors
            case("status-only non-utf8 body pass",
                 ["run", req("binary", "/v1/clubs/binary", '[expect]\nstatus = 200\n'),
                  "--env", "demo"], 0)
            case("json check non-utf8 body error",
                 ["run", req("binaryjson", "/v1/clubs/binary",
                             '[expect]\nstatus = 200\n\n[[expect.json]]\n'
                             'pointer = "/memberCount"\ntype = "number"\n'),
                  "--env", "demo"], 2)

            # P3 depth limit is incomplete exit 2, not drift exit 1
            with open(os.path.join(tmp, "contracts", "deep.json"), "w") as f:
                f.write("[" * 70 + "1" + "]" * 70)
            case("contract depth limit incomplete error",
                 ["run", req("deep", "/v1/clubs/deep",
                             '[expect]\nstatus = 200\nbaseline = "contracts/deep.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="depth")


            # --- Sol R2 regressions (60/100 HOLD) ---
            # P1 early error: unknown top-level field named = credential
            early_secret = "early-error-secret-value"
            early = raw_req("earlyleak", 'version = 1\nname = "earlyleak"\nmethod = "GET"\n'
                                         'url = "{{baseUrl}}/v1/clubs/auth"\n'
                                         '"%s" = "x"\n\n[auth]\ntype = "bearer"\n'
                                         'secret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'
                                         % early_secret)
            code, out, err = run(["run", early, "--env", "demo", "--format", "json"],
                                 {"KIRIM_API_TOKEN": early_secret})
            try:
                e_ok = secret_absent(json.loads(out), early_secret, out, err)
            except Exception:
                e_ok = False
            results.append(("early unknown-field error redacted", 2, code, e_ok and code == 2))
            print(f"{'PASS' if e_ok and code == 2 else 'FAIL'}  early unknown-field error redacted: exit {code}")

            # P2 unicode JSON Pointer must not trap; report emitted
            case("unicode pointer pass",
                 ["run", req("unicodeptr", "/v1/clubs/unicode",
                             '[expect]\nstatus = 200\n\n[[expect.json]]\n'
                             'pointer = "/é/🙂"\ntype = "number"\n'),
                  "--env", "demo", "--format", "json"], 0, want_in_stdout='"verdict":"pass"')

            # P2 empty TOML key defeats strict validation
            case("empty expect key config error",
                 ["run", req("emptykey", "/v1/clubs/500",
                             '[expect]\n"" = "unexpected"\nstauts = 200\n'),
                  "--env", "demo"], 2, want_in_stdout="unknown expect field")

            # P2 duplicate decoded JSON keys hide drift
            case("duplicate decoded keys error",
                 ["run", v("dupkeys", "/v1/clubs/dup-keys"), "--env", "demo"], 2,
                 want_in_stdout="duplicate")
            with open(os.path.join(tmp, "contracts", "dup.json"), "w") as f:
                f.write('{"memberCount": 18, "member\\u0043ount": 19}')
            case("duplicate baseline keys error",
                 ["run", req("dupbase", "/v1/clubs/42",
                             '[expect]\nstatus = 200\nbaseline = "contracts/dup.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="duplicate")

            # P2 status-only still enforces 2MiB processing limit
            case("status-only over-limit body error",
                 ["run", req("bigstatus", "/v1/clubs/big", '[expect]\nstatus = 200\n'),
                  "--env", "demo"], 2, want_in_stdout="exceeds processing limit")


            # --- Sol R3 regressions (74/100 HOLD) ---
            def hits():
                with urllib.request.urlopen("http://127.0.0.1:18231/__hits", timeout=5) as r:
                    return json.loads(r.read())["hits"]

            auth_transport_cases(raw_req, hits)

            # P1 bearer = request filename, pre-secret errors must not echo path
            path_secret = "pathsecret-token-xyz"
            for label, text in [
                ("malformed toml", 'version = [\n[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n'),
                ("extra auth key", 'version = 1\nurl = "{{baseUrl}}/v1/clubs/auth"\n\n[auth]\n'
                                   'type = "bearer"\nsecret = "KIRIM_API_TOKEN"\nextra = "y"\n'),
                ("missing secret env", 'version = 1\nurl = "{{baseUrl}}/v1/clubs/auth"\n\n[auth]\n'
                                       'type = "bearer"\nsecret = "KIRIM_API_TOKEN"\n'),
            ]:
                ppath = os.path.join(tmp, "requests", path_secret + ".toml")
                with open(ppath, "w") as f:
                    f.write(text)
                env = {} if label == "missing secret env" else {"KIRIM_API_TOKEN": path_secret}
                code, out, err = run(["run", ppath, "--env", "demo", "--format", "json"], env)
                try:
                    ok = secret_absent(json.loads(out), path_secret, out, err)
                except Exception:
                    ok = False
                results.append((f"path=secret {label} redacted", 2, code, ok and code == 2))
                print(f"{'PASS' if ok and code == 2 else 'FAIL'}  path=secret {label} redacted: exit {code}")
            code, out, err = run(["run", "requests/get-club.toml", "--" + path_secret],
                                 {"KIRIM_API_TOKEN": path_secret})
            ok = path_secret not in out + err and code == 2
            results.append(("unknown option=secret not echoed", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  unknown option=secret not echoed: exit {code}")

            # P2 invalid baseline rejected pre-transport: zero requests sent
            with open(os.path.join(tmp, "contracts", "dup2.json"), "w") as f:
                f.write('{"id": 42, "\\u0069d": 43}')
            before = hits()
            case("dup baseline pre-send error",
                 ["run", raw_req("duppost", 'version = 1\nname = "duppost"\nmethod = "POST"\n'
                                            'url = "{{baseUrl}}/v1/clubs/42"\nbody = "x"\n\n'
                                            '[expect]\nstatus = 200\nbaseline = "contracts/dup2.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="duplicate")
            after = hits()
            ok = after == before
            results.append(("dup baseline zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  dup baseline zero requests sent: hits {before}->{after}")

            # P2 dup scan not quadratic: 100k keys well under old ~21s
            t0 = time.time()
            code, out, err = run(["run", req("manykeys", "/v1/clubs/many-keys",
                                             '[expect]\nstatus = 200\n\n[[expect.json]]\n'
                                             'pointer = "/k99999"\ntype = "number"\n'),
                                  "--env", "demo"])
            secs = time.time() - t0
            ok = code == 0 and secs < 5
            results.append(("many-keys dup scan fast", 0, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  many-keys dup scan fast: exit {code} in {secs:.2f}s")

            # P3 empty key alone (no sibling typo) still config error
            case("empty expect key alone config error",
                 ["run", req("emptyalone", "/v1/clubs/500",
                             '[expect]\n"" = "unexpected"\n'),
                  "--env", "demo"], 2, want_in_stdout="unknown expect field")

            # --- Sol R4 regressions (88/100 HOLD) ---
            # P2 baseline deeper than comparator limit: pre-send exit 2, zero hits
            with open(os.path.join(tmp, "contracts", "deep65.json"), "w") as f:
                f.write("[" * 65 + "1" + "]" * 65)
            before = hits()
            case("deep65 baseline pre-send error",
                 ["run", raw_req("deeppost", 'version = 1\nname = "deeppost"\nmethod = "POST"\n'
                                            'url = "{{baseUrl}}/v1/clubs/42"\nbody = "x"\n\n'
                                            '[expect]\nstatus = 200\nbaseline = "contracts/deep65.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="depth")
            after = hits()
            ok = after == before
            results.append(("deep65 baseline zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  deep65 baseline zero requests sent: hits {before}->{after}")

            # Audit: baseline over processing LIMIT also pre-send, zero hits
            with open(os.path.join(tmp, "contracts", "huge.json"), "w") as f:
                f.write('{"id": 42, "pad": "' + "x" * 2097152 + '"}')
            before = hits()
            case("huge baseline pre-send error",
                 ["run", raw_req("hugepost", 'version = 1\nname = "hugepost"\nmethod = "POST"\n'
                                            'url = "{{baseUrl}}/v1/clubs/42"\nbody = "x"\n\n'
                                            '[expect]\nstatus = 200\nbaseline = "contracts/huge.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="exceeds processing limit")
            after = hits()
            ok = after == before
            results.append(("huge baseline zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  huge baseline zero requests sent: hits {before}->{after}")

            # P2 wide baseline comparison indexed, not quadratic:
            # 20k baseline keys vs 100k-key response (old: get_field scan per key)
            with open(os.path.join(tmp, "contracts", "wide20k.json"), "w") as f:
                f.write("{" + ",".join('"k%d":%d' % (i, i) for i in range(20000)) + "}")
            t0 = time.time()
            code, out, err = run(["run", req("widebase", "/v1/clubs/many-keys",
                                             '[expect]\nstatus = 200\nbaseline = "contracts/wide20k.json"\n'),
                                  "--env", "demo"])
            secs = time.time() - t0
            ok = code == 0 and secs < 5
            results.append(("wide baseline compare fast", 0, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  wide baseline compare fast: exit {code} in {secs:.2f}s")

            # --- Sol R5 regressions (88/100 HOLD) ---
            # P2 drift diagnostics bounded: 128 required fields x
            # 10,000 empty objects = 1.28M mismatches, stored capped,
            # total exact, truncated flagged, exit 1 (was arena OOM 101)
            with open(os.path.join(tmp, "contracts", "base128.json"), "w") as f:
                f.write('{"clubs":[{' + ",".join('"f%d":%d' % (i, i) for i in range(128)) + '}]}')
            code, out, err = run(["run", req("drift128", "/v1/clubs/many-empty",
                                             '[expect]\nstatus = 200\nbaseline = "contracts/base128.json"\n'),
                                  "--env", "demo", "--format", "json"])
            try:
                parsed = json.loads(out)
                ok = (code == 1 and parsed["failed"] == 1280000 and parsed["passed"] == 1
                      and parsed["checks_total"] == 1280001 and parsed["truncated"] is True
                      and len(parsed["checks"]) <= 100 and len(out) < 65536)
            except Exception:
                ok = False
            results.append(("drift diagnostics bounded exact total", 1, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  drift diagnostics bounded exact total: exit {code}")

            # P2 baseline size cap before full load: 300MiB sparse
            # baseline exit 2 pre-send, zero hits (was arena OOM 101)
            huge_path = os.path.join(tmp, "contracts", "huge300.json")
            with open(huge_path, "wb") as f:
                f.write(b'{"pad":"')
                f.truncate(300 * 1024 * 1024)
            before = hits()
            case("300MiB baseline bounded-read pre-send error",
                 ["run", raw_req("huge300post", 'version = 1\nname = "huge300post"\nmethod = "POST"\n'
                                                'url = "{{baseUrl}}/v1/clubs/42"\nbody = "x"\n\n'
                                                '[expect]\nstatus = 200\nbaseline = "contracts/huge300.json"\n'),
                  "--env", "demo"], 2, want_in_stdout="exceeds processing limit")
            after = hits()
            ok = after == before
            results.append(("300MiB baseline zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  300MiB baseline zero requests sent: hits {before}->{after}")
            os.remove(huge_path)

            # Audit: oversize request/env files bounded-read exit 2, zero hits
            big_req = os.path.join(tmp, "requests", "bigreq.toml")
            with open(big_req, "wb") as f:
                f.write(b'version = 1\n#')
                f.truncate(3 * 1024 * 1024)
            before = hits()
            case("oversize request file bounded-read error",
                 ["run", big_req, "--env", "demo"], 2,
                 want_in_stdout="request file")
            with open(os.path.join(tmp, "environments", "big.toml"), "wb") as f:
                f.write(b'name = "big"\n#')
                f.truncate(3 * 1024 * 1024)
            case("oversize env file bounded-read error",
                 ["run", req("bigenv", "/v1/clubs/42", '[expect]\nstatus = 200\n'),
                  "--env", "big"], 2,
                 want_in_stdout="environment file")
            after = hits()
            ok = after == before
            results.append(("oversize request/env zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  oversize request/env zero requests sent: hits {before}->{after}")

            # --- Sol R6 regressions (78/100 HOLD) ---
            # P1 truncation before redaction: bearer straddling the
            # 512B diagnostic cutoff must not leak all-but-last-char.
            strad = "straddle-secret-0123456789abcdef"
            strad_key = "k" * 471 + strad + "tailtail"
            with open(os.path.join(tmp, "contracts", "strad.json"), "w") as f:
                json.dump({strad_key: 1}, f)
            for fmt in ("json", "text"):
                code, out, err = run(
                    ["run", raw_req("strad" + fmt,
                                    'version = 1\nname = "strad"\nmethod = "GET"\n'
                                    'url = "{{baseUrl}}/v1/clubs/42"\n\n'
                                    '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n'
                                    '[expect]\nstatus = 200\nbaseline = "contracts/strad.json"\n'),
                     "--env", "demo", "--format", fmt],
                    {"KIRIM_API_TOKEN": strad})
                ok = code == 1 and strad not in out + err and strad[:-1] not in out + err
                if fmt == "json":
                    try:
                        ok = ok and secret_absent(json.loads(out), strad, out, err)
                    except Exception:
                        ok = False
                results.append((f"secret straddling 512B diag cutoff redacted {fmt}", 1, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  secret straddling 512B diag cutoff redacted {fmt}: exit {code}")

            # P1 same across the 1024B error cutoff (unknown field name)
            strad_field = "f" * 970 + strad + "tailtail"
            for fmt in ("json", "text"):
                code, out, err = run(
                    ["run", raw_req("straderr" + fmt,
                                    'version = 1\nname = "straderr"\nmethod = "GET"\n'
                                    'url = "{{baseUrl}}/v1/clubs/42"\n'
                                    f'"{strad_field}" = 1\n\n'
                                    '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n'
                                    '[expect]\nstatus = 200\n'),
                     "--env", "demo", "--format", fmt],
                    {"KIRIM_API_TOKEN": strad})
                ok = code == 2 and strad not in out + err and strad[:-1] not in out + err
                if fmt == "json":
                    try:
                        ok = ok and secret_absent(json.loads(out), strad, out, err)
                    except Exception:
                        ok = False
                results.append((f"secret straddling 1024B error cutoff redacted {fmt}", 2, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  secret straddling 1024B error cutoff redacted {fmt}: exit {code}")

            # P2 expanded headers cumulative OOM: 128 headers x 1MiB
            # env value under 256MiB RLIMIT_AS must exit 2 pre-send.
            with open(os.path.join(tmp, "environments", "bigval.toml"), "w") as f:
                f.write('name = "bigval"\n\n[variables]\nbaseUrl = "http://127.0.0.1:18231"\n')
                f.write('big = "' + "x" * (1024 * 1024) + '"\n')
                f.write('mid = "' + "y" * 100000 + '"\n')
            hdr_text = ('version = 1\nname = "bighdr"\nmethod = "GET"\n'
                        'url = "{{baseUrl}}/v1/clubs/42"\n\n[headers]\n'
                        + "".join(f'h{i} = "{{{{big}}}}"\n' for i in range(128))
                        + '\n[expect]\nstatus = 200\n')
            before = hits()
            import resource
            def limit_as():
                resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))
            env = dict(os.environ)
            env.pop("KIRIM_API_TOKEN", None)
            try:
                p = subprocess.run([BIN, "run", raw_req("bighdr", hdr_text),
                                    "--env", "bigval", "--format", "json"],
                                   capture_output=True, text=True, cwd=ROOT, env=env,
                                   timeout=15, preexec_fn=limit_as)
                code, out, err = p.returncode, p.stdout, p.stderr
            except subprocess.TimeoutExpired:
                code, out, err = -99, "", "TIMEOUT"
            after = hits()
            ok = code == 2 and "expanded headers" in out and after == before
            results.append(("expanded headers cumulative limit pre-send", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  expanded headers cumulative limit pre-send: exit {code} hits {before}->{after}")

            # P3 transport classification spoofed by URL text
            code, out, err = run(["run", raw_req(
                "spoof", 'version = 1\nname = "spoof"\nmethod = "GET"\n'
                         'url = "http://127.0.0.1:18239/bytes over"\n\n[expect]\nstatus = 200\n')])
            ok = code == 2 and "transport error" in out and "exceeds processing limit" not in out
            results.append(("url containing 'bytes over' not size error", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  url containing 'bytes over' not size error: exit {code}")

            # P3 visit-budget exhaustion: totals are lower bounds,
            # flagged separately from diagnostics truncation.
            code, out, err = run(["run", req("drift32k", "/v1/clubs/many-empty-32k",
                                             '[expect]\nstatus = 200\nbaseline = "contracts/base128.json"\n'),
                                  "--env", "demo", "--format", "json"])
            try:
                parsed = json.loads(out)
                ok = (code == 1 and parsed["budget_exhausted"] is True
                      and parsed["totals_exact"] is False
                      and parsed["truncated"] is True
                      and 0 < parsed["failed"] < 128 * 32000
                      and "budget" in parsed["error"])
            except Exception:
                ok = False
            results.append(("budget exhausted totals lower-bound flagged", 1, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  budget exhausted totals lower-bound flagged: exit {code}")

            # Audit: expanded URL and oversize secret bounded pre-send
            before = hits()
            case("expanded url over limit pre-send error",
                 ["run", raw_req("bigurl", 'version = 1\nname = "bigurl"\nmethod = "GET"\n'
                                            'url = "{{baseUrl}}/{{mid}}"\n\n[expect]\nstatus = 200\n'),
                  "--env", "bigval"], 2, want_in_stdout="expanded url exceeds limit")
            case("oversize secret env pre-send error",
                 ["run", "requests/get-club-auth.toml", "--env", "demo"], 2,
                 env_extra={"KIRIM_API_TOKEN": "y" * 9000},
                 want_in_stdout="secret environment variable exceeds limit")
            after = hits()
            ok = after == before
            results.append(("expanded url/secret zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  expanded url/secret zero requests sent: hits {before}->{after}")

            # R7 P1 percent-encoded bearer in query: literal hidden
            # is not enough, encoded forms are reversible. Upper,
            # lower, and form (+ for space) in text + JSON, raw and
            # parsed, plus transport-error diagnostic path.
            import re as _re, urllib.parse as _up
            r7_secret = "tok+en/with=chars and%space"
            r7_enc = _up.quote(r7_secret, safe="")
            r7_lower = _re.sub(r"%([0-9A-F]{2})", lambda m: "%" + m.group(1).lower(), r7_enc)
            r7_form = _up.quote_plus(r7_secret, safe="")
            r7_forms = [r7_secret, r7_enc, r7_lower, r7_form]
            for fmt in ("text", "json"):
                code, out, err = run(["run", raw_req(
                    "r7enc", 'version = 1\nname = "r7enc"\nmethod = "GET"\n'
                             f'url = "{{{{baseUrl}}}}/v1/clubs/42?token={r7_enc}&t2={r7_lower}&t3={r7_form}"\n\n'
                             '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", fmt], {"KIRIM_API_TOKEN": r7_secret})
                ok = code in (1, 2) and all(f not in out + err for f in r7_forms)
                if fmt == "json":
                    try:
                        ok = ok and all(secret_absent(json.loads(out), f, out, err) for f in r7_forms)
                    except Exception:
                        ok = False
                results.append((f"percent-encoded bearer scrubbed {fmt}", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  percent-encoded bearer scrubbed {fmt}: exit {code}")
            # transport diagnostic echoes URL: encoded form scrubbed
            r7_secret2 = "tok+en/with=chars%tok"
            r7_enc2 = _up.quote(r7_secret2, safe="")
            r7_lower2 = _re.sub(r"%([0-9A-F]{2})", lambda m: "%" + m.group(1).lower(), r7_enc2)
            code, out, err = run(["run", raw_req(
                "r7trans", 'version = 1\nname = "r7trans"\nmethod = "GET"\n'
                           f'url = "http://127.0.0.1:18239/v1?token={r7_lower2}&t2={r7_enc2}"\n\n'
                           '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                "--format", "json"], {"KIRIM_API_TOKEN": r7_secret2})
            ok = code == 2 and "transport error" in out and all(
                f not in out + err for f in (r7_secret2, r7_enc2, r7_lower2))
            results.append(("percent-encoded bearer scrubbed transport diag", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  percent-encoded bearer scrubbed transport diag: exit {code}")

            # R7 P2 single nested header chain: 256 aliases resolving
            # to ~980k must exit 2 pre-send under 256MiB, not trap 101.
            with open(os.path.join(tmp, "environments", "chain.toml"), "w") as f:
                f.write('[variables]\nbaseUrl = "http://127.0.0.1:18231"\n')
                pad = "x" * 3830
                f.write(f'v0 = "{pad}"\n')
                for i in range(1, 256):
                    f.write(f'v{i} = "{{{{v{i-1}}}}}{pad}"\n')
            before = hits()
            env = dict(os.environ); env.pop("KIRIM_API_TOKEN", None)
            try:
                p = subprocess.run([BIN, "run", raw_req(
                    "chainhdr", 'version = 1\nname = "chainhdr"\nmethod = "GET"\n'
                                'url = "{{baseUrl}}/v1/clubs/42"\n\n[headers]\nh = "{{v255}}"\n\n[expect]\nstatus = 200\n'),
                    "--env", "chain", "--format", "json"],
                    capture_output=True, text=True, cwd=ROOT, env=env,
                    timeout=15, preexec_fn=limit_as)
                code, out, err = p.returncode, p.stdout, p.stderr
            except subprocess.TimeoutExpired:
                code, out, err = -99, "", "TIMEOUT"
            after = hits()
            ok = code == 2 and "expanded headers" in out and after == before
            results.append(("nested header chain budget pre-send", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  nested header chain budget pre-send: exit {code} hits {before}->{after}")
            # Same chain through URL and body paths: bounded exit 2.
            before = hits()
            case("nested url chain budget pre-send error",
                 ["run", raw_req("chainurl", 'version = 1\nname = "chainurl"\nmethod = "GET"\n'
                                             'url = "{{baseUrl}}/{{v255}}"\n\n[expect]\nstatus = 200\n'),
                  "--env", "chain"], 2, want_in_stdout="expanded url exceeds limit")
            case("nested body chain budget pre-send error",
                 ["run", raw_req("chainbody", 'version = 1\nname = "chainbody"\nmethod = "POST"\n'
                                              'url = "{{baseUrl}}/v1/clubs/42"\nbody = "{{v255}}{{v255}}"\n\n[expect]\nstatus = 200\n'),
                  "--env", "chain"], 2, want_in_stdout="too large")
            after = hits()
            ok = after == before
            results.append(("nested url/body chain zero requests sent", 0, after - before, ok))
            print(f"{'PASS' if ok else 'FAIL'}  nested url/body chain zero requests sent: hits {before}->{after}")

            # R8 P1 mixed-case hex + one unreserved char encoded:
            # variant enumeration leaks; decoded-span redaction must
            # catch every encoding in text/JSON/url/transport error.
            r8_secret = "tok+en/with=chars and%space"
            r8_mixed = "tok%2Ben%2fwith%3Dchars%20and%25space"
            r8_one = "%74ok%2Ben%2Fwith%3Dchars%20and%25space"
            for fmt in ("text", "json"):
                code, out, err = run(["run", raw_req(
                    "r8enc", 'version = 1\nname = "r8enc"\nmethod = "GET"\n'
                             f'url = "{{{{baseUrl}}}}/v1/clubs/42?token={r8_mixed}&t2={r8_one}"\n\n'
                             '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", fmt], {"KIRIM_API_TOKEN": r8_secret})
                ok = code in (1, 2) and all(f not in out + err for f in (r8_secret, r8_mixed, r8_one))
                if fmt == "json":
                    try:
                        ok = ok and all(secret_absent(json.loads(out), f, out, err)
                                        for f in (r8_secret, r8_mixed, r8_one))
                    except Exception:
                        ok = False
                results.append((f"mixed-case encoded bearer scrubbed {fmt}", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  mixed-case encoded bearer scrubbed {fmt}: exit {code}")
            # transport path needs a header-valid secret (no space)
            r8_tsecret = "tok+en/with=chars%space"
            r8_tmixed = "tok%2Ben%2fwith%3Dchars%25space"
            r8_tone = "%74ok%2Ben%2Fwith%3Dchars%25space"
            code, out, err = run(["run", raw_req(
                "r8trans", 'version = 1\nname = "r8trans"\nmethod = "GET"\n'
                           f'url = "http://127.0.0.1:18239/v1?token={r8_tmixed}&t2={r8_tone}"\n\n'
                           '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                "--format", "json"], {"KIRIM_API_TOKEN": r8_tsecret})
            ok = code == 2 and "transport error" in out and all(
                f not in out + err for f in (r8_tsecret, r8_tmixed, r8_tone))
            results.append(("mixed-case encoded bearer scrubbed transport diag", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  mixed-case encoded bearer scrubbed transport diag: exit {code}")

            # R8 P3 undefined {{too large}} must name the missing
            # variable, not blame the byte limit (url + header paths).
            code, out, err = run(["run", raw_req(
                "r8var", 'version = 1\nname = "r8var"\nmethod = "GET"\n'
                         'url = "{{baseUrl}}/{{too large}}"\n\n[expect]\nstatus = 200\n'),
                "--env", "demo"])
            ok = code == 2 and "missing required variable: too large" in out \
                and "exceeds limit" not in out
            results.append(("undefined too-large var named url", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  undefined too-large var named url: exit {code}")
            code, out, err = run(["run", raw_req(
                "r8varh", 'version = 1\nname = "r8varh"\nmethod = "GET"\n'
                          'url = "{{baseUrl}}/v1/clubs/42"\n\n[headers]\nh = "{{too large}}"\n\n[expect]\nstatus = 200\n'),
                "--env", "demo"])
            ok = code == 2 and "missing required variable: too large" in out \
                and "cumulative" not in out
            results.append(("undefined too-large var named header", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  undefined too-large var named header: exit {code}")

            # R9 P1 double-encoded bearer via nested return_to URL:
            # one-layer decode leaks. Structural fix: query values
            # always redacted in reports (whole query omitted), transport
            # errors never echo raw URL.
            r9_secret = "tok+en/with=chars%space"
            r9_inner = "https://cb.example/done?token=" + _up.quote(r9_secret, safe="")
            r9_double = _up.quote(r9_inner, safe="")
            r9_triple = _up.quote(r9_double, safe="")
            r9_forms = [r9_secret, _up.quote(r9_secret, safe=""), r9_double, r9_triple]
            for fmt in ("text", "json"):
                code, out, err = run(["run", raw_req(
                    "r9nested", 'version = 1\nname = "r9nested"\nmethod = "GET"\n'
                                f'url = "{{{{baseUrl}}}}/v1/clubs/42?return_to={r9_double}&page=2"\n\n'
                                '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", fmt], {"KIRIM_API_TOKEN": r9_secret})
                ok = code in (0, 1) and all(f not in out + err for f in r9_forms) \
                    and "?***" in out and "return_to" not in out and "page" not in out
                if fmt == "json":
                    try:
                        ok = ok and all(secret_absent(json.loads(out), f, out, err) for f in r9_forms)
                    except Exception:
                        ok = False
                results.append((f"double-encoded nested bearer query redacted {fmt}", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  double-encoded nested bearer query redacted {fmt}: exit {code}")
            code, out, err = run(["run", raw_req(
                "r9triple", 'version = 1\nname = "r9triple"\nmethod = "GET"\n'
                            f'url = "{{{{baseUrl}}}}/v1/clubs/42?return_to={r9_triple}"\n\n'
                            '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                "--env", "demo", "--format", "json"], {"KIRIM_API_TOKEN": r9_secret})
            ok = code in (0, 1) and all(f not in out + err for f in r9_forms) and "?***" in out and "return_to" not in out
            results.append(("triple-encoded nested bearer query redacted json", code, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  triple-encoded nested bearer query redacted json: exit {code}")
            code, out, err = run(["run", raw_req(
                "r9trans", 'version = 1\nname = "r9trans"\nmethod = "GET"\n'
                           f'url = "http://127.0.0.1:18239/v1?return_to={r9_double}"\n\n'
                           '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                "--format", "json"], {"KIRIM_API_TOKEN": r9_secret})
            ok = code == 2 and "transport error" in out \
                and all(f not in out + err for f in r9_forms) and "?***" in out and "return_to" not in out
            results.append(("double-encoded nested bearer transport diag", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  double-encoded nested bearer transport diag: exit {code}")
            # Query values redacted always, even without auth.
            code, out, err = run(["run", raw_req(
                "r9plain", 'version = 1\nname = "r9plain"\nmethod = "GET"\n'
                           'url = "{{baseUrl}}/v1/clubs/42?api_key=hunter2value&page=2"\n\n[expect]\nstatus = 200\n'),
                "--env", "demo", "--format", "json"])
            ok = code in (0, 1) and "hunter2value" not in out + err and "api_key" not in out and "?***" in out
            results.append(("query values redacted without auth", code, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  query values redacted without auth: exit {code}")

            # R10 P1 semicolon query: ?api_key=prefix;<secret>=signature
            # printed secret as preserved key. Whole query omitted.
            r10_secret = "s3cr3t-semicolon-value"
            for fmt in ("text", "json"):
                code, out, err = run(["run", raw_req(
                    "r10semi", 'version = 1\nname = "r10semi"\nmethod = "GET"\n'
                               f'url = "{{{{baseUrl}}}}/v1/clubs/42?api_key=prefix;{r10_secret}=signature"\n\n'
                               '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", fmt], {"KIRIM_API_TOKEN": r10_secret})
                ok = code in (0, 1) and r10_secret not in out + err and "api_key" not in out and "?***" in out
                if fmt == "json":
                    try:
                        ok = ok and secret_absent(json.loads(out), r10_secret, out, err)
                    except Exception:
                        ok = False
                results.append((f"semicolon query secret omitted {fmt}", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  semicolon query secret omitted {fmt}: exit {code}")
            code, out, err = run(["run", raw_req(
                "r10trans", 'version = 1\nname = "r10trans"\nmethod = "GET"\n'
                           f'url = "http://127.0.0.1:18239/v1?api_key=prefix;{r10_secret}=signature"\n\n'
                           '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                "--format", "json"], {"KIRIM_API_TOKEN": r10_secret})
            ok = code == 2 and "transport error" in out and r10_secret not in out + err and "api_key" not in out and "?***" in out
            results.append(("semicolon query secret transport diag", 2, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  semicolon query secret transport diag: exit {code}")
            # Secret as query key / bare segment, no auth: whole query gone.
            code, out, err = run(["run", raw_req(
                "r10key", 'version = 1\nname = "r10key"\nmethod = "GET"\n'
                          f'url = "{{{{baseUrl}}}}/v1/clubs/42?{r10_secret}&x=1;{r10_secret}"\n\n[expect]\nstatus = 200\n'),
                "--env", "demo", "--format", "json"])
            ok = code in (0, 1) and r10_secret not in out + err and "?***" in out
            results.append(("query key secret omitted without auth", code, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  query key secret omitted without auth: exit {code}")

            # R11 P1: URL-valued request name with encoded bearer in
            # query payload leaked heading + JSON name. Comprehensive:
            # every free-text field gets whole-query omission.
            import base64 as _b64
            r11_secret = "tok+en/with=chars%space"
            r11_inner = "https://cb.example/done?token=" + _up.quote(r11_secret, safe="")
            r11_payload = _up.quote(r11_inner, safe="")
            r11_forms = [r11_secret, _up.quote(r11_secret, safe=""), r11_payload,
                         _b64.b64encode(r11_secret.encode()).decode(),
                         _b64.urlsafe_b64encode(r11_secret.encode()).decode(),
                         r11_secret.encode().hex()]
            for fmt in ("text", "json"):
                code, out, err = run(["run", raw_req(
                    "r11name", 'version = 1\n'
                               f'name = "https://cb.example/done?payload={r11_payload}"\n'
                               'method = "GET"\nurl = "{{baseUrl}}/v1/clubs/42"\n\n'
                               '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", fmt], {"KIRIM_API_TOKEN": r11_secret})
                ok = code in (0, 1) and all(f not in out + err for f in r11_forms) \
                    and "?***" in out and "payload" not in out
                if fmt == "json":
                    try:
                        ok = ok and all(secret_absent(json.loads(out), f, out, err) for f in r11_forms)
                    except Exception:
                        ok = False
                results.append((f"url-valued name query omitted {fmt}", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  url-valued name query omitted {fmt}: exit {code}")
            # Relative-URL name + base64/hex secret in name.
            for label, nm in (("relative", f"/cb?token={_up.quote(r11_secret, safe='')}"),
                              ("base64", "cb " + _b64.b64encode(r11_secret.encode()).decode()),
                              ("hex", "cb " + r11_secret.encode().hex())):
                code, out, err = run(["run", raw_req(
                    "r11" + label, 'version = 1\n'
                               f'name = "{nm}"\n'
                               'method = "GET"\nurl = "{{baseUrl}}/v1/clubs/42"\n\n'
                               '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'),
                    "--env", "demo", "--format", "json"], {"KIRIM_API_TOKEN": r11_secret})
                ok = code in (0, 1) and all(f not in out + err for f in r11_forms)
                results.append((f"name {label} secret redacted json", code, code, ok))
                print(f"{'PASS' if ok else 'FAIL'}  name {label} secret redacted json: exit {code}")
            # Pointer (check label) carrying query payload.
            code, out, err = run(["run", raw_req(
                "r11ptr", 'version = 1\nname = "r11ptr"\nmethod = "GET"\n'
                          'url = "{{baseUrl}}/v1/clubs/42"\n\n'
                          '[auth]\ntype = "bearer"\nsecret = "KIRIM_API_TOKEN"\n\n[expect]\nstatus = 200\n'
                          f'[[expect.json]]\npointer = "/cb?payload={r11_payload}"\ntype = "number"\n'),
                "--env", "demo", "--format", "json"], {"KIRIM_API_TOKEN": r11_secret})
            ok = code in (1, 2) and all(f not in out + err for f in r11_forms) and "payload" not in out
            results.append(("pointer query payload omitted json", code, code, ok))
            print(f"{'PASS' if ok else 'FAIL'}  pointer query payload omitted json: exit {code}")

            # deterministic JSON report: 10 identical repeats
            outs = set()
            codes = set()
            for _ in range(10):
                code, out, _ = run(["run", "requests/get-club.toml", "--env", "demo", "--format", "json"])
                outs.add(out)
                codes.add(code)
            det_ok = len(outs) == 1 and codes == {0}
            parsed = json.loads(next(iter(outs))) if outs else {}
            det_ok = det_ok and parsed.get("verdict") == "pass" and parsed.get("passed") == 2
            results.append(("deterministic json x10", 0, 0 if det_ok else 1, det_ok))
            print(f"{'PASS' if det_ok else 'FAIL'}  deterministic json x10: {len(outs)} distinct outputs")
    finally:
        server.terminate()
        server.wait(timeout=5)

    failed = [r for r in results if not r[3]]
    print(f"\n{len(results) - len(failed)}/{len(results)} acceptance cases passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
