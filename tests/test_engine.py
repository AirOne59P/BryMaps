import gzip

import pytest

import bryton_build as bb
import bryton_dat as bd
from conftest import BOUNDS
from mapbox_vector_tile.Mapbox import vector_tile_pb2 as pb

QUIET = lambda *_: None  # noqa: E731


def features(path, block, z):
    """{(x, y): [(layer, {props}, geometry)]}"""
    buf = open(path, "rb").read()
    s = bd.parse(buf)[1][block - 1].sections[z]
    out = {}
    for i, v in enumerate(s.table):
        if v == bd.EMPTY:
            continue
        t = pb.tile()
        t.ParseFromString(gzip.decompress(bd.record(buf, s, i)[2]))
        out[s.xmin + i // s.height, s.ymin + i % s.height] = [
            (L.name, {L.keys[f.tags[k]]: bb.pyval(L.values[f.tags[k + 1]]) for k in range(0, len(f.tags), 2)},
             tuple(f.geometry)) for L in t.layers for f in L.features]
    return out


def classes(feats, layer):
    return {p.get("class") for cell in feats.values() for n, p, _ in cell if n == layer}


def build(src, out, **kw):
    return bb.build(src, out, "test", "CTT", BOUNDS, log=QUIET, **kw)


def test_blocks_and_classes(region, tmp_path):
    p = build(region(), tmp_path)
    assert classes(features(p, 1, 9), "transportation") == {"primary"}
    assert classes(features(p, 1, 12), "water") == {"lake"}          # pond kept, pool dropped
    assert classes(features(p, 3, 14), "transportation") == {"path"}
    assert classes(features(p, 2, 12), "place") == {"city"}


def test_parallel_output_is_identical(region, tmp_path, monkeypatch):
    src = region()
    one = open(build(src, tmp_path, workers=1), "rb").read()
    monkeypatch.setattr(bb, "PARALLEL_MIN_CELLS", 0)
    assert open(build(src, tmp_path, workers=2), "rb").read() == one


def test_service_mode_adds_only_service_roads(region, tmp_path):
    src = region(only=lambda z, x, y: True)
    n = features(build(src, tmp_path), 1, 12)
    s = features(build(src, tmp_path, z12_mode="service"), 1, 12)
    count = lambda f, c: sum(p.get("class") == c for cell in f.values() for _, p, _ in cell)  # noqa: E731
    assert count(s, "minor") == count(n, "minor")
    assert count(s, "service") > count(n, "service")


def test_neighbour_completes_border_but_adds_no_cell(region, tmp_path):
    mid = bb.bbox_for(BOUNDS, 9)[0]
    west = region("w.mbtiles", only=lambda z, x, y: x <= bb.lonlat_to_tms(3.15, 50.7, z)[0])
    east = region("e.mbtiles", offset=40, only=lambda z, x, y: x >= bb.lonlat_to_tms(3.15, 50.7, z)[0])
    assert mid
    alone = features(build(west, tmp_path), 3, 14)
    both = features(build(west, tmp_path, neighbours=[east]), 3, 14)
    assert set(alone) == set(both)
    border = bb.lonlat_to_tms(3.15, 50.7, 14)[0]
    assert all(len(v) == (2 if x == border else 1) for (x, _), v in both.items())


def test_identical_features_are_not_duplicated(region, tmp_path):
    a, b = region("a.mbtiles"), region("b.mbtiles")
    assert features(build(a, tmp_path), 1, 12) == features(build(a, tmp_path, neighbours=[b]), 1, 12)


@pytest.mark.parametrize("code", ["CNOR", "C", "", "cno", "C\u00c9X", None])
def test_bad_code_is_refused(region, tmp_path, code):
    with pytest.raises(ValueError):
        bb.build(region(), tmp_path, "x", code, BOUNDS, log=QUIET)


@pytest.mark.parametrize("b", [(3, 50), (4, 50, 3, 51), (3, 51, 4, 50), (float("nan"), 0, 1, 1), "abcd"])
def test_bad_bounds_are_refused(b):
    with pytest.raises(ValueError):
        bb.check_bounds(b)


def test_poles_and_antimeridian_stay_inside_the_grid():
    for z in (9, 14):
        x0, x1, y0, y1 = bb.bbox_for((-180, -90, 180, 90), z)
        assert (x0, x1, y0, y1) == (0, 2 ** z - 1, 0, 2 ** z - 1)


def test_name_cannot_escape_the_folder(region, tmp_path):
    p = bb.build(region(), tmp_path, "../../etc/x", "CTT", BOUNDS, log=QUIET)
    assert (tmp_path / p.split("/")[-1]).exists()


def test_failed_build_leaves_nothing(region, tmp_path, monkeypatch):
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(bb, "gz", lambda raw: b"broken")
    with pytest.raises(ValueError):
        build(region(), out)
    assert list(out.iterdir()) == []


def test_validate_detects_damage(region, tmp_path):
    p = build(region(), tmp_path)
    data = open(p, "rb").read()
    for bad in (b"", b"garbage" * 20, data[:-300], data[:len(data) // 2]):
        f = tmp_path / "bad.dat"
        f.write_bytes(bad)
        with pytest.raises(ValueError):
            bd.validate(f)


def test_rider450_layout(region, tmp_path):
    p = build(region(), tmp_path, layout="U01")
    data = open(p, "rb").read()
    assert data[:10] == b"UCTT01\x01\x01\x00\x00"
    blocks = bd.parse(data)[1]
    assert [sorted(b.sections) for b in blocks] == [[9, 14], [9, 10, 11, 12], [12]]
    roads = features(p, 1, 14)
    assert classes(roads, "transportation") == {"primary", "minor", "service", "path"}
    assert all({"ramp", "oneway"} <= set(props) for cell in roads.values() for _, props, _ in cell)
    assert {n for cell in features(p, 3, 12).values() for n, _, _ in cell} == {"water"}


def test_fill_covers_the_neighbour_too(region, tmp_path):
    edge = lambda z: bb.lonlat_to_tms(3.15, 50.7, z)[0]  # noqa: E731
    west = region("w.mbtiles", only=lambda z, x, y: x <= edge(z))
    east = region("e.mbtiles", offset=40, only=lambda z, x, y: x >= edge(z))
    a = features(build(west, tmp_path, neighbours=[east], layout="U01", fill=True), 1, 14)
    b = features(build(east, tmp_path, neighbours=[west], layout="U01", fill=True), 1, 14)
    assert set(a) == set(b) and {x for x, _ in a} == set(range(bb.bbox_for(BOUNDS, 14)[0], bb.bbox_for(BOUNDS, 14)[1] + 1))


def test_lines_are_cut_to_factory_size_without_gaps():
    pts = [(i, i % 7) for i in range(1000)]
    out = [bb.decode_geom(g)[0]["pts"] for g in bb.factory_size(2, bb.encode_geom([{"pts": pts, "closed": False}] * 2), 100)]
    assert max(map(len, out)) <= 100
    half = out[:len(out) // 2]
    assert all(a[-1] == b[0] for a, b in zip(half, half[1:]))
    assert half[0] + [p for part in half[1:] for p in part[1:]] == pts


def test_polygons_are_cut_to_factory_size_and_keep_their_area():
    import math
    ring = lambda r, n: [(round(2000 + r * math.cos(2 * math.pi * i / n)), round(2000 + r * math.sin(2 * math.pi * i / n))) for i in range(n)]  # noqa: E731
    outer, hole = ring(1900, 1500), ring(600, 700)[::-1]
    assert bb.ring_area(outer) > 0 > bb.ring_area(hole)
    out = [bb.decode_geom(g) for g in bb.factory_size(3, bb.encode_geom(
        [{"pts": outer, "closed": True}, {"pts": hole, "closed": True}]), 100)]
    assert len(out) > 1 and max(sum(len(p["pts"]) for p in f) for f in out) <= bb.MAX_POLY
    area = sum(bb.ring_area(p["pts"]) for f in out for p in f)
    assert abs(area / (bb.ring_area(outer) + bb.ring_area(hole)) - 1) < 0.002


def test_bike_filter(tmp_path):
    from conftest import mbtiles, tile
    line = [(0, 0), (4000, 4000)]
    way = lambda *p: ("transportation", 2, list(p), line)  # noqa: E731
    t = tile([way(("class", "path"), ("subclass", "footway")),
              way(("class", "path"), ("subclass", "footway"), ("bicycle", "yes")),
              way(("class", "path"), ("subclass", "cycleway")),
              way(("class", "service"), ("service", "parking_aisle")), way(("class", "service"))])
    tiles = {(z, *bb.lonlat_to_tms(3.1, 50.7, z)): t for z in (9, 12, 14)}
    src = mbtiles(tmp_path / "b.mbtiles", tiles)
    n = lambda **k: len(sum(features(build(src, tmp_path, layout="U01", **k), 1, 14).values(), []))  # noqa: E731
    assert (n(), n(bike=True)) == (5, 3)
