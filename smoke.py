#!/usr/bin/env python3
"""Kirim slice 0 acceptance smoke: fixture server + CLI exit-code matrix."""
import json
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(ROOT, "kirim")
SECRET = "fixture-secret-token-do-not-print"
results = []


def run(args, env_extra=None):
    env = dict(os.environ)
    env.pop("KIRIM_API_TOKEN", None)
    if env_extra:
        env.update(env_extra)
    p = subprocess.run([BIN] + args, capture_output=True, text=True, cwd=ROOT, env=env)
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
                 want_in_stdout="missing secret environment variable: KIRIM_API_TOKEN")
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
