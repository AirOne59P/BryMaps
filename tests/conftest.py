import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "engine"), str(ROOT / "brymaps")]
import bryton_build as bb  # noqa: E402
from mapbox_vector_tile.Mapbox import vector_tile_pb2 as pb  # noqa: E402

BOUNDS = (3.0, 50.6, 3.3, 50.8)


def tile(features):
    """features: [(layer, type, props, [points...])]"""
    t, layers = pb.tile(), {}
    for name, typ, props, pts in features:
        b = layers.setdefault(name, bb.LayerBuilder(name))
        b.add(typ, bb.encode_geom([{"pts": pts, "closed": typ == 3}]), props)
    t.layers.extend(b.L for b in layers.values())
    return t.SerializeToString()


def mbtiles(path, tiles):
    db = sqlite3.connect(path)
    db.execute("create table tiles(zoom_level int, tile_column int, tile_row int, tile_data blob)")
    db.execute("create table metadata(name text, value text)")
    db.execute("insert into metadata values('planetiler:osm:osmosisreplicationtime','2026-12-30T21:20:00Z')")
    db.executemany("insert into tiles values(?,?,?,?)", [(*k, v) for k, v in tiles.items()])
    db.commit()
    db.close()
    return path


@pytest.fixture
def region(tmp_path):
    """A small region: every cell of the bbox has a road, a pond, a village and a path."""
    def make(name="a.mbtiles", offset=0, only=None):
        tiles = {}
        for z in (9, 10, 11, 12, 13, 14):
            x0, x1, y0, y1 = bb.bbox_for(BOUNDS, z)
            for x in range(x0, x1 + 1):
                for y in range(y0, y1 + 1):
                    if only and not only(z, x, y):
                        continue
                    road = [(0, 100 + offset), (4096, 200 + offset)]
                    tiles[z, x, y] = tile([
                        ("transportation", 2, [("class", "primary")], [(0, 5), (4096, 5)]),
                        ("transportation", 2, [("class", "minor")], road),
                        ("transportation", 2, [("class", "service")], [(7, 7), (900, 900 + offset)]),
                        ("transportation", 2, [("class", "path"), ("subclass", "cycleway")], road),
                        ("water", 3, [("class", "pond")], [(0, 0), (50, 0), (50, 50)]),
                        ("water", 3, [("class", "swimming_pool")], [(0, 0), (9, 0), (9, 9)]),
                        ("place", 1, [("name", "Tourcoing"), ("class", "city")], [(2000, 2000)]),
                    ])
        return mbtiles(tmp_path / name, tiles)
    return make
