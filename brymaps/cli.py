#!/usr/bin/env python3
"""BryMaps without the window.

  cli.py list belg                         regions whose id or name contains "belg"
  cli.py build belgium --with france       Belgium, border tiles completed with France
  cli.py build my-area --pbf area.osm.pbf --bounds 2.8,50.5,3.4,50.9
  cli.py backup ~/bryton | cli.py install map.dat | cli.py check map.dat
"""
import argparse
import sys
from pathlib import Path

import core


def pick(regions, rid):
    r = next((r for r in regions if r["id"] == rid), None)
    if not r:
        sys.exit(f"unknown region {rid!r} - try: cli.py list {rid[:4]}")
    return dict(r)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list")
    p.add_argument("text", nargs="?", default="")
    p = sub.add_parser("build")
    p.add_argument("region")
    p.add_argument("--with", dest="neighbours", action="append", default=[], metavar="REGION")
    p.add_argument("--pbf", action="append", default=[],
                   help="URL or file to use instead of Geofabrik (repeat: region, then each --with)")
    p.add_argument("--layout", choices=["auto", *core.DETAILS], default="auto",
                   help="map format: P00 (Aero 60), U01 (Rider 450), auto = as on the connected device")
    p.add_argument("--detail", choices=sorted({d for v in core.DETAILS.values() for d in v}),
                   help="P00: native, service, z13, z14 - U01: full, bike (no pavements or car parks)")
    p.add_argument("--bounds", help="west,south,east,north")
    p.add_argument("--name")
    p.add_argument("--code")
    p.add_argument("--out", default=".")
    p = sub.add_parser("backup")
    p.add_argument("dest")
    for c in ("install", "check"):
        p = sub.add_parser(c)
        p.add_argument("dat")
    for c in ("backup", "install"):
        sub.choices[c].add_argument("--device", help="mount point (default: detect)")
    a = ap.parse_args()
    log = lambda s: print(s, flush=True)  # noqa: E731

    try:
        if a.cmd == "check":
            for (b, z), n in core.bryton_dat.validate(a.dat).items():
                print(f"block {b} z{z}: {n} tiles")
        elif a.cmd in ("backup", "install"):
            dev = Path(a.device) if a.device else core.find_device()
            if not dev:
                sys.exit("no Bryton found - plug it in, or use --device")
            print(core.backup(dev, a.dest, log) if a.cmd == "backup" else core.install(a.dat, dev, log, trusted=bool(a.device)))
        else:
            regions = core.load_regions(log)
            if a.cmd == "list":
                q = a.text.lower()
                for r in regions:
                    if q in r["id"].lower() or q in r["name"].lower():
                        print(f"{r['id']:32s} {r['bytes'] / 1e6:8.0f} MB  {r['name']}")
                return
            ids = [a.region, *a.neighbours]
            if a.pbf and len(a.pbf) != len(ids):
                sys.exit("give one --pbf per region, in the same order")
            known = {r["id"] for r in regions}
            bounds = core.bryton_build.check_bounds(a.bounds.split(",")) if a.bounds else None
            todo = []
            for i, rid in enumerate(ids):
                r = pick(regions, rid) if rid in known or not a.pbf else {"id": rid, "name": rid, "bbox": bounds}
                if a.pbf:
                    r["pbf"] = a.pbf[i]
                todo.append(r)
            layout = a.layout
            if layout == "auto":
                dev = core.find_device()
                layout = (core.device_layout(dev) if dev else None) or "P00"
                log(f"Map format: {layout}" + ("" if dev else " (no device connected, use --layout to choose)"))
            path, date = core.build_map(todo, a.out, a.name, a.code, a.detail, bounds, log, layout=layout)
            print(f"{path}\nOSM data: {date}")
    except (RuntimeError, ValueError, OSError) as e:
        sys.exit(f"error: {e}")


if __name__ == "__main__":
    main()
