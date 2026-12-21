#!/usr/bin/env python3
"""Run every Wrapped script in order and keep their printed tables in
out/report.txt. A failing script is reported and the rest still run.

  python3 run_all.py            all of them
  python3 run_all.py 05 10      only these (by number)
"""
import subprocess
import sys
import time
from pathlib import Path

import common as c

HERE = Path(__file__).resolve().parent


def main() -> None:
    wanted = sys.argv[1:]
    scripts = sorted(p for p in HERE.glob("[0-9][0-9]_*.py")
                     if not wanted or p.name[:2] in wanted)
    c.OUT.mkdir(parents=True, exist_ok=True)
    report = c.OUT / "report.txt"
    failed = []
    with report.open("w", encoding="utf-8") as rep:
        rep.write(f"Parlamonitor Wrapped {c.YEAR} - {time.strftime('%Y-%m-%d %H:%M')}\n"
                  f"API: {c.API}\n")
        for script in scripts:
            c.log(f"\n=== {script.name}")
            t = time.time()
            res = subprocess.run([sys.executable, str(script)], cwd=HERE,
                                 stdout=subprocess.PIPE, text=True)
            sys.stdout.write(res.stdout)
            rep.write(f"\n\n=== {script.name}\n{res.stdout}")
            if res.returncode:
                failed.append(script.name)
                rep.write(f"\n!!! {script.name} failed (exit {res.returncode})\n")
            c.log(f"=== {script.name}: {'FAILED' if res.returncode else 'ok'} "
                  f"in {time.time() - t:.0f}s")
    print(f"\nReport: {report}")
    if failed:
        print("Failed: " + ", ".join(failed))
        sys.exit(1)


if __name__ == "__main__":
    main()
