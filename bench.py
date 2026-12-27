#!/usr/bin/env python3
"""Measure kirim binary size, startup median/p95 (30 runs), peak RSS."""
import os, resource, statistics, subprocess, sys, time
ROOT = os.path.dirname(os.path.abspath(__file__))
BIN = os.path.join(ROOT, "kirim")
print(f"binary_bytes={os.path.getsize(BIN)}")
times = []
rss_kb = 0
for _ in range(30):
    t0 = time.perf_counter_ns()
    p = subprocess.run([BIN, "--version"], capture_output=True)
    times.append((time.perf_counter_ns() - t0) / 1e6)
    assert p.returncode == 0
times.sort()
print(f"startup_ms_median={statistics.median(times):.2f}")
print(f"startup_ms_p95={times[int(len(times) * 0.95) - 1]:.2f}")
print(f"startup_ms_min={times[0]:.2f} max={times[-1]:.2f} n=30")
pid = os.fork()
if pid == 0:
    devnull = os.open(os.devnull, os.O_WRONLY)
    os.dup2(devnull, 1)
    os.execv(BIN, [BIN, "--version"])
_, status, ru = os.wait4(pid, 0)
print(f"peak_rss_kb={ru.ru_maxrss} (ru_maxrss, --version run)")
