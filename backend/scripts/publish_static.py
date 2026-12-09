"""Run one signal cycle and write a static data bundle for the GitHub Pages build.

Usage: python scripts/publish_static.py OUT_DIR
Writes OUT_DIR/data/{snapshot,drivers,simulations,betas}.json and OUT_DIR/py/*.py
(the pure-Python engine, loaded by Pyodide in the browser for "Analyze text").
"""
from __future__ import annotations

import asyncio
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.signals.drivers import DRIVERS  # noqa: E402
from app.signals.engine import simulate  # noqa: E402
from app.signals.router import drivers as drivers_route  # noqa: E402
from app.signals.runner import get_runner  # noqa: E402

PY_FILES = ["__init__.py", "drivers.py", "engine.py", "geo.py", "universe.py", "sources.py"]


def dump(path: Path, obj) -> None:
    path.write_text(json.dumps(obj, default=str, separators=(",", ":")))


async def main(out: Path) -> None:
    data = out / "data"
    data.mkdir(parents=True, exist_ok=True)
    r = get_runner()
    snap = await r.cycle(force=True)
    # second pass picks up betas/reactions computed from the first
    snap = await r.cycle(force=False)
    dump(data / "snapshot.json", snap)
    dump(data / "drivers.json", await drivers_route())
    sims = {}
    for d in DRIVERS:
        sims[d.id] = {"up": simulate(d.id, 1.0, r.betas), "down": simulate(d.id, -1.0, r.betas)}
    dump(data / "simulations.json", sims)
    dump(data / "betas.json", {k: v for k, v in r.betas.items() if v.get("n")})
    py = out / "py"
    py.mkdir(exist_ok=True)
    for f in PY_FILES:
        shutil.copy(ROOT / "app" / "signals" / f, py / f)
    c = snap.get("counts", {})
    print(f"snapshot {snap['generated_at']}: {c}")
    for name, s in snap.get("sources", {}).items():
        print(f"  {name}: ok={s.get('ok')} {s.get('detail')}")


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1] if len(sys.argv) > 1 else "static-out")))
