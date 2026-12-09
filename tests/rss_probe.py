#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
RSS 探针：启动一次非 ASan 求解进程（默认 e=+0.45, Q=1, N=256），
等待其结束后用 RUSAGE_CHILDREN 读取该子进程峰值 RSS（Linux ru_maxrss，KiB）。

加 --thermal 时改为测量两段调温模式（默认参考工况、N=256）。

本探针进程只启动这一个子进程，因此读数即求解进程峰值 RSS。

用法: python3 tests/rss_probe.py --solver build/solver
      python3 tests/rss_probe.py --solver build/solver --thermal
输出最后一行: RSS_KB=<整数>
"""
import argparse
import json
import resource
import subprocess
import sys
import tempfile
import os


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--solver", required=True)
    ap.add_argument("--offset", type=float, default=0.45)
    ap.add_argument("--flow", type=float, default=1.0)
    ap.add_argument("--grid", type=int, default=256)
    ap.add_argument("--thermal", action="store_true")
    ap.add_argument("--length1", type=float, default=2.0)
    ap.add_argument("--length2", type=float, default=0.01)
    ap.add_argument("--wall1", type=float, default=1.0)
    ap.add_argument("--wall2", type=float, default=0.0)
    ap.add_argument("--limit", type=float, default=0.7)
    args = ap.parse_args()

    if args.thermal:
        cmd = [args.solver, "--thermal",
               "--flow", repr(args.flow),
               "--length1", repr(args.length1),
               "--length2", repr(args.length2),
               "--wall1", repr(args.wall1),
               "--wall2", repr(args.wall2),
               "--limit", repr(args.limit),
               "--grid", str(args.grid), "--json"]
    else:
        cmd = [args.solver, "--offset", repr(args.offset), "--flow", repr(args.flow),
               "--grid", str(args.grid), "--json"]
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR", "/tmp")) as td:
        out_path = os.path.join(td, "out.json")
        with open(out_path, "wb") as out_f:
            proc = subprocess.run(cmd, stdout=out_f, stderr=subprocess.PIPE)
        if proc.returncode != 0:
            sys.stderr.write(proc.stderr.decode(errors="replace"))
            print("RSS_KB=-1")
            return 1
        with open(out_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not data.get("ok"):
            sys.stderr.write("solver reported ok=false\n")
            print("RSS_KB=-1")
            return 1

    rss_kb = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    print(f"RSS_KB={rss_kb}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
