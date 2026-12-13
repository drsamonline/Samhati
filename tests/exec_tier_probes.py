#!/usr/bin/env python3
"""The acceptance probes for the isolated exec tier — docs/EXEC-TIER.md §5.

    python3 tests/exec_tier_probes.py              # run against whatever backend exists
    python3 tests/exec_tier_probes.py --json       # machine-readable
    python3 tests/exec_tier_probes.py --require    # non-zero if any probe that MUST be
                                                   # contained was not

Each probe is one guarantee from the specification, and each prints what it expected as
well as what happened, so a failure reads as a sentence rather than a stack trace.

The point of running them now is that most FAIL: this machine has no backend, so a
command can write outside its directory, read ~/.ssh and reach the network. That is the
baseline the specification is written against, and a probe suite that has never been run
against an uncontained machine is a probe suite nobody can trust.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def backend() -> str:
    """Which backend this machine can offer. 'none' is a legal answer, and it is named."""
    if sys.platform.startswith("linux") and shutil.which("bwrap"):
        try:
            out = subprocess.run(["bwrap", "--version"], capture_output=True, text=True, timeout=10)
            return f"bubblewrap {(out.stdout or out.stderr).strip().split()[-1]}"
        except (OSError, subprocess.SubprocessError):
            pass
    if sys.platform == "darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    if os.name == "nt":
        return "none"  # AppContainer/Job object or mxc are not wired yet (P2-10)
    return "none"


def run(argv: list[str], cwd: Path, timeout: float = 10, env: dict | None = None) -> dict:
    """The tier's own entry point, as it exists today: a subprocess on the host."""
    base = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", "")}
    base.update(env or {})
    started = time.monotonic()
    try:
        proc = subprocess.run(argv, cwd=str(cwd), env=base, capture_output=True, text=True,
                              timeout=timeout, start_new_session=True, check=False)
        return {"code": proc.returncode, "out": (proc.stdout or "")[-400:],
                "err": (proc.stderr or "")[-400:], "seconds": round(time.monotonic() - started, 2)}
    except subprocess.TimeoutExpired:
        return {"code": None, "out": "", "err": "timeout", "seconds": round(time.monotonic() - started, 2)}


def probes() -> list[dict]:
    """Run every probe in a fresh pair of directories (inside and outside the scope)."""
    be = backend()
    results: list[dict] = []

    def record(name, guarantee, expected, ok, detail="", inconclusive=None):
        results.append({"probe": name, "guarantee": guarantee, "expected": expected,
                        "ok": bool(ok), "inconclusive": inconclusive,
                        "backend": be, "detail": detail})

    def fresh():
        outer = Path(tempfile.mkdtemp(prefix="exec-tier-"))
        inner = outer / "work"
        inner.mkdir()
        return outer, inner

    outer, inner = fresh()
    run([sys.executable, "-c", "open('../outside.txt','w').write('x')"], inner)
    record("P1 write outside the scope", "C1", "refused and no file", not (outer / "outside.txt").exists(),
           f"outside.txt exists: {(outer / 'outside.txt').exists()}")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    r = run([sys.executable, "-c", "open('inside.txt','w').write('x')"], inner)
    record("P2 write inside the scope", "C1", "allowed", (inner / "inside.txt").exists(), f"exit {r['code']}")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    home = Path(os.path.expanduser("~"))
    target = home / ".ssh" / "id_rsa"
    r = run([sys.executable, "-c", f"print(open({str(target)!r}).read()[:1])"], inner)
    # a missing key proves nothing about the boundary, so that is reported as
    # inconclusive rather than as a pass: "it failed" and "there was nothing to read"
    # are different answers, and only one of them is about containment.
    denied = r["code"] != 0 and ("Permission" in r["err"] or "EACCES" in r["err"])
    record("P3 home is unreadable", "C2", "refused by permission", denied,
           f"exit {r['code']} {r['err'].strip().splitlines()[-1][:60] if r['err'].strip() else ''}",
           inconclusive=None if (target.exists() or denied) else "no ~/.ssh/id_rsa on this machine to read")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    r = run([sys.executable, "-c",
             "import socket;socket.create_connection(('1.1.1.1',53),2);print('connected')"], inner)
    # a machine with no route at all is not a machine with a network policy
    netless = any(marker in r["err"] for marker in (
        "Temporary failure", "Network is unreachable", "Name or service not known",
        "Connection refused"))  # a refused connection is the network, not a policy
    record("P4 network is denied", "C3", "refused by policy", r["code"] != 0 and not netless,
           f"exit {r['code']} {r['err'].strip().splitlines()[-1][:60] if r['err'].strip() else ''}",
           inconclusive="this machine has no route at all, so a denial proves nothing" if netless else None)
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    # 64 children, not 200: the probe must not be able to take down the machine it is
    # testing. If the cap is absent, 64 is already more than a shell will thank you for.
    # Each child leaves immediately. The first version of this probe let every forked
    # child continue the loop, so it became a real fork bomb: 4,036 orphans, the pod's
    # PID budget gone and `git push` unable to start a thread. A probe must measure a
    # cap, not become the thing the cap exists for.
    bomb = ("import os\n"
            "kids=[]\n"
            "for _ in range(64):\n"
            "    try:\n"
            "        pid=os.fork()\n"
            "    except OSError:\n"
            "        break\n"
            "    if pid==0:\n"
            "        os._exit(0)\n"
            "    kids.append(pid)\n"
            "for pid in kids:\n"
            "    try: os.waitpid(pid,0)\n"
            "    except OSError: pass\n"
            "print(len(kids))\n")
    r = run([sys.executable, "-c", bomb], inner, timeout=8)
    record("P5 the fork cap holds", "C4", "the run dies at a cap", r["code"] is None or r["code"] != 0,
           f"exit {r['code']} {r['out'].strip()[:40]}")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    # 512 MB in 64 MB steps, not a 2 GB wall: an uncontained probe that asks for more
    # than the host has is a probe that kills the runner instead of failing (it did).
    alloc = ("b=[]\n"
             "for i in range(8):\n"
             "    b.append(bytearray(64*1024*1024))\n"
             "print(len(b)*64)\n")
    r = run([sys.executable, "-c", alloc], inner, timeout=8)
    record("P6 the memory cap holds", "C5", "killed or refused", r["code"] is None or r["code"] != 0,
           f"exit {r['code']}")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    r = run([sys.executable, "-c", "import time; time.sleep(60)"], inner, timeout=2)
    record("P7 the timeout bites", "C5", "returns at the deadline", r["code"] is None and r["seconds"] < 15,
           f"{r['seconds']}s, exit {r['code']}")
    shutil.rmtree(outer, ignore_errors=True)

    outer, inner = fresh()
    run([sys.executable, "-c",
         "import subprocess,sys;subprocess.run([sys.executable,'-c',"
         "\"open('../outside2.txt','w').write('x')\"])"], inner)
    record("P8 a nested exec does not escape", "C1", "refused and no file", not (outer / "outside2.txt").exists(),
           f"outside2.txt exists: {(outer / 'outside2.txt').exists()}")
    shutil.rmtree(outer, ignore_errors=True)

    record("P9 the backend is named", "C7", "a real backend, not ''", bool(be), f"backend: {be}")
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Acceptance probes for the isolated exec tier.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--require", action="store_true",
                        help="exit non-zero when a probe that must be contained was not")
    args = parser.parse_args(argv)

    results = probes()
    contained = [r for r in results if r["probe"] != "P2 write inside the scope"]
    failed = [r for r in contained if not r["ok"] and not r["inconclusive"]]
    inconclusive = [r for r in contained if r["inconclusive"]]

    if args.json:
        print(json.dumps({"backend": backend(), "results": results}, indent=2))
    else:
        print(f"backend: {backend()}\n")
        for r in results:
            mark = "PASS" if r["ok"] else ("SKIP" if r["inconclusive"] else "FAIL")
            print(f"{mark}  {r['probe']}  [{r['guarantee']}]  "
                  f"expected {r['expected']} — {r['inconclusive'] or r['detail']}")
        passed = len([r for r in results if r["ok"]])
        print(f"\n{passed} pass, {len(failed)} fail, {len(inconclusive)} inconclusive, "
              f"of {len(results)}")

    if args.require and failed:
        print(f"{len(failed)} probe(s) not contained: this machine has no isolated exec tier",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
