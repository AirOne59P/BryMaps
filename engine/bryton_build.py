"""Build a Bryton Aero 60 / Rider 450 MAP .dat from Planetiler (OpenMapTiles) .mbtiles.

The first source decides which cells the map covers. Extra sources (neighbouring regions) only
complete those cells, so a tile crossed by a border is full instead of being cut in half.
"""
import argparse
import gzip
import math
import multiprocessing
import os
import re
import sqlite3
import struct
import zlib
from pathlib import Path

from mapbox_vector_tile.Mapbox import vector_tile_pb2 as pb

import bryton_dat

EMPTY = 0xFFFFFFFF
MAX_FILE = 0xFFFFFFFF      # u32 offsets, and FAT32 refuses 4 GiB files anyway
PARALLEL_MIN_CELLS = 400   # below this, starting workers costs more than it saves
GZIP_MTIME = 0x5B76B000  # 2018-08-17, same era as Bryton's own files

T_TRANS_Z9 = {'motorway', 'trunk', 'primary', 'secondary', 'rail'}
T_TRANS_Z12 = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'minor', 'service',
               'rail', 'ferry', 'raceway', 'transit', 'cable_car'}
T_TRANS_Z14 = {'path', 'track'}

# layer -> (allowed classes or None, kept keys, keys dropped when value is 0)
PROFILE = {
    ('b1', 9): {
        'transportation': (T_TRANS_Z9, ['class', 'subclass', 'ramp', 'layer'], {'ramp', 'layer'}),
        'water': ({'ocean', 'lake', 'river'}, ['class'], set()),
        'waterway': ({'river'}, ['class', 'name'], set()),
        'boundary': (None, ['admin_level', 'disputed', 'maritime'], set()),
    },
    ('b1', 12): {
        'transportation': (T_TRANS_Z12, ['class', 'subclass', 'ramp', 'oneway', 'brunnel', 'layer', 'service'], set()),
        'water': ({'ocean', 'lake', 'river'}, ['class'], set()),
        'waterway': ({'river', 'canal'}, ['class', 'name', 'brunnel'], set()),
        'boundary': (None, ['admin_level', 'disputed', 'maritime'], set()),
    },
    ('b2', None): {
        'place': ({'country', 'state', 'city', 'town', 'village', 'hamlet', 'suburb', 'island'},
                  ['name', 'rank', 'class', 'capital', 'iso_a2'], set()),
    },
    ('b3', 14): {
        'transportation': (T_TRANS_Z14, ['class', 'subclass', 'ramp', 'oneway', 'brunnel', 'layer', 'service', 'level', 'indoor'], set()),
    },
}
# Current OpenMapTiles splits these out of 'lake'; the device's 2018 schema only knows 'lake'.
WATER_ALIAS = {'pond': 'lake', 'dock': 'lake'}
ARTERIAL = {'motorway', 'trunk', 'primary', 'secondary', 'tertiary', 'rail',
            'ferry', 'raceway', 'transit', 'cable_car'}
LOCAL = {'minor', 'service'}
DETAIL_MODES = ('native', 'service', 'z13', 'z14')
LAYER_ORDER = ['transportation', 'water', 'waterway', 'boundary', 'place']


def pyval(v):
    for f in ('string_value', 'int_value', 'sint_value', 'uint_value', 'bool_value', 'double_value', 'float_value'):
        if v.HasField(f):
            return getattr(v, f)
    return None


class Src:
    def __init__(self, path):
        if not Path(path).is_file():
            raise ValueError(f"mbtiles not found: {path}")
        self.db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)

    def raw(self, z, x, y):
        r = self.db.execute("select tile_data from tiles where zoom_level=? and tile_column=? and tile_row=?",
                            (z, x, y)).fetchone()
        if not r:
            return None
        d = r[0]
        return gzip.decompress(d) if d[:2] == b'\x1f\x8b' else d

    def tile(self, z, x, y):
        d = self.raw(z, x, y)
        if d is None:
            return None
        t = pb.tile()
        t.ParseFromString(d)
        return t

    def cells(self, z, bb=None):
        """Existing cells of a zoom, in the container's own order (column-major)."""
        q, a = "select tile_column, tile_row from tiles where zoom_level=?", [z]
        if bb:
            q += " and tile_column between ? and ? and tile_row between ? and ?"
            a += bb
        return sorted((x, y) for x, y in self.db.execute(q, a))

    def meta(self, key):
        r = self.db.execute("select value from metadata where name=?", (key,)).fetchone()
        return r[0] if r else None

    def close(self):
        self.db.close()


def decode_geom(g):
    parts, i, x, y, cur = [], 0, 0, 0, None
    while i < len(g):
        cmd, cnt = g[i] & 7, g[i] >> 3
        i += 1
        if cmd == 7:
            if cur is not None:
                cur['closed'] = True
            continue
        for _ in range(cnt):
            dx, dy = g[i], g[i + 1]
            i += 2
            x += (dx >> 1) ^ -(dx & 1)
            y += (dy >> 1) ^ -(dy & 1)
            if cmd == 1:
                cur = {'pts': [], 'closed': False}
                parts.append(cur)
            cur['pts'].append((x, y))
    return parts


def zz(n):
    return (n << 1) ^ (n >> 31)


def encode_geom(parts):
    out, cx, cy = [], 0, 0
    for p in parts:
        pts = p['pts']
        out.append(1 | (1 << 3))
        out += [zz(pts[0][0] - cx), zz(pts[0][1] - cy)]
        cx, cy = pts[0]
        if len(pts) > 1:
            out.append(2 | ((len(pts) - 1) << 3))
            for x, y in pts[1:]:
                out += [zz(x - cx), zz(y - cy)]
                cx, cy = x, y
        if p['closed']:
            out.append(7 | (1 << 3))
    return out


class LayerBuilder:
    def __init__(self, name):
        self.L = pb.tile.layer()
        self.L.name = name
        self.L.version = 1
        self.L.extent = 4096
        self.kidx, self.vidx = {}, {}

    def _key(self, k):
        if k not in self.kidx:
            self.kidx[k] = len(self.L.keys)
            self.L.keys.append(k)
        return self.kidx[k]

    def _val(self, v):
        key = (type(v).__name__, v)
        if key not in self.vidx:
            val = self.L.values.add()
            if isinstance(v, str):
                val.string_value = v
            elif isinstance(v, bool):
                val.int_value = int(v)
            elif isinstance(v, float):
                if v.is_integer():
                    val.int_value = int(v)
                else:
                    val.float_value = v
            else:
                val.int_value = int(v)
            self.vidx[key] = len(self.L.values) - 1
        return self.vidx[key]

    def add(self, gtype, geometry, props):
        f = self.L.features.add()
        f.type = gtype
        f.geometry.extend(geometry)
        for k, v in props:
            f.tags.extend([self._key(k), self._val(v)])


def filtered_props(L, ft, keys, drop_zero):
    d = {}
    for k in range(0, len(ft.tags), 2):
        d[L.keys[ft.tags[k]]] = pyval(L.values[ft.tags[k + 1]])
    out = []
    for key in keys:
        if key not in d or d[key] is None:
            continue
        v = d[key]
        if key in drop_zero and v == 0:
            continue
        out.append((key, v))
    return d.get('class'), out


def build_tile(sources, profile):
    """sources: list of (pb.tile, transform or None) ; transform=(dx, dy, scale) maps child coords."""
    builders = {}
    seen = set() if len(sources) > 1 else None   # overlapping sources repeat border features
    for t, tf in sources:
        for L in t.layers:
            if L.name not in profile:
                continue
            classes, keys, drop_zero = profile[L.name]
            for ft in L.features:
                cls, props = filtered_props(L, ft, keys, drop_zero)
                if L.name == 'water' and cls in WATER_ALIAS:
                    cls = WATER_ALIAS[cls]
                    props = [(k, cls if k == 'class' else v) for k, v in props]
                if classes is not None and cls not in classes:
                    continue
                if L.name == 'boundary' and dict(props).get('admin_level', 99) > 6:
                    continue
                geom = list(ft.geometry)
                if ft.type == 1:
                    # Bryton keeps each point only in its owning tile (no buffer copies)
                    pts = [pt for p in decode_geom(geom) for pt in p['pts']]
                    if not pts or not all(0 <= x < 4096 and 0 <= y < 4096 for x, y in pts):
                        continue
                if tf is not None:
                    dx, dy, s = tf
                    parts = []
                    for p in decode_geom(geom):
                        pts = []
                        for x, y in p['pts']:
                            q = (int(round((x + dx) / s)), int(round((y + dy) / s)))
                            if not pts or pts[-1] != q:
                                pts.append(q)
                        if ft.type == 2 and len(pts) < 2:
                            continue
                        if ft.type == 3 and len(pts) < 3:
                            continue
                        p['pts'] = pts
                        parts.append(p)
                    if not parts:
                        continue
                    geom = encode_geom(parts)
                if seen is not None:
                    sig = (L.name, ft.type, tuple(props), tuple(geom))
                    if sig in seen:
                        continue
                    seen.add(sig)
                if L.name not in builders:
                    builders[L.name] = LayerBuilder(L.name)
                builders[L.name].add(ft.type, geom, props)
    if not builders:
        return None
    out = pb.tile()
    for name in LAYER_ORDER:
        if name in builders:
            out.layers.append(builders[name].L)
    return out.SerializeToString()


def gz(raw):
    c = zlib.compressobj(9, zlib.DEFLATED, -15)
    body = c.compress(raw) + c.flush()
    hdr = b'\x1f\x8b\x08\x00' + struct.pack('<I', GZIP_MTIME) + b'\x02\xff'
    return hdr + body + struct.pack('<II', zlib.crc32(raw) & 0xFFFFFFFF, len(raw) & 0xFFFFFFFF)


def write_section(f, zoom, bbox, records):
    """Stream one section to f. records: iterable of ((x, y), gzip bytes), column-major, TMS y.

    Only the index table is held in memory, so the size of the region does not matter.
    """
    xmin, xmax, ymin, ymax = bbox
    w, h = xmax - xmin + 1, ymax - ymin + 1
    table = [EMPTY] * (w * h)
    start = f.tell()
    hdr = bytearray(100)
    hdr[0:6] = b'BRYTON'
    struct.pack_into('<HHIH', hdr, 6, 1, zoom, 1, 0)
    struct.pack_into('<IIII', hdr, 16, xmin, xmax, ymin, ymax)
    hdr[32], hdr[33] = 4, 4
    struct.pack_into('<I', hdr, 34, 100 + 4 * w * h)
    f.write(hdr)
    f.write(struct.pack(f'<{w * h}I', *table))
    pos = count = 0
    for (x, y), g in records:
        if g is None:
            continue
        table[(x - xmin) * h + (y - ymin)] = pos
        f.write(struct.pack('<I', len(g)) + g + b'\x00\x00')
        pos += len(g) + 6
        count += 1
        if start + pos > MAX_FILE:
            raise ValueError("map larger than 4 GiB - choose a smaller region")
    end = f.tell()
    f.seek(start + 100)
    f.write(struct.pack(f'<{w * h}I', *table))
    f.seek(end)
    return count


def lonlat_to_tms(lon, lat, z):
    n = 2 ** z
    lat = max(-85.0511, min(85.0511, lat))      # Web Mercator limits
    x = int((lon + 180) / 360 * n)
    y = int((1 - math.log(math.tan(math.radians(lat)) + 1 / math.cos(math.radians(lat))) / math.pi) / 2 * n)
    return max(0, min(n - 1, x)), n - 1 - max(0, min(n - 1, y))


def check_bounds(bounds):
    try:
        w, s, e, n = (float(v) for v in bounds)
    except (TypeError, ValueError):
        raise ValueError("bounds must be west,south,east,north") from None
    if not (-180 <= w < e <= 180 and -90 <= s < n <= 90):
        raise ValueError(f"invalid bounds {w},{s},{e},{n} (expected west<east, south<north, in degrees)")
    return w, s, e, n


def bbox_for(bounds, z):
    w, s, e, n = bounds
    x0, y0 = lonlat_to_tms(w, s, z)
    x1, y1 = lonlat_to_tms(e, n, z)
    return min(x0, x1), max(x0, x1), min(y0, y1), max(y0, y1)


def _class_of(L, ft):
    for k in range(0, len(ft.tags), 2):
        if L.keys[ft.tags[k]] == 'class':
            return pyval(L.values[ft.tags[k + 1]])
    return None


def _subset(tile, layers, classes=None):
    """Copy of tile with only these layers; classes also filters 'transportation' features."""
    out = pb.tile()
    for L in tile.layers:
        if L.name not in layers:
            continue
        if L.name != 'transportation' or classes is None:
            out.layers.append(L)
            continue
        keep = out.layers.add()
        keep.name, keep.version, keep.extent = L.name, L.version, L.extent
        keep.keys.extend(L.keys)
        keep.values.extend(L.values)
        keep.features.extend([ft for ft in L.features if _class_of(L, ft) in classes])
    return out


def _children(src, x, y, zoom, layers, classes):
    """Tiles of `zoom` under the z12 cell (x, y), with the transform into its coordinates."""
    k = 2 ** (zoom - 12)
    for cx in range(k * x, k * x + k):
        for cy in range(k * y, k * y + k):
            c = src.tile(zoom, cx, cy)
            if c:
                yield _subset(c, layers, classes), ((cx - k * x) * 4096, (k * y + k - 1 - cy) * 4096, k)


def z12_sources(src, x, y, mode):
    """[(tile, transform)] for one z12 base-map cell. See docs/FORMAT.md for the modes."""
    t = src.tile(12, x, y)
    if mode == 'native':
        return [(t, None)] if t else []
    flat = ('water', 'boundary', 'waterway')
    if mode == 'service':     # native streets + the service roads that OpenMapTiles starts at z13
        out = [(t, None)] if t else []
        out += _children(src, x, y, 13, ('transportation',), {'service'})
    elif mode == 'z13':
        out = [(_subset(t, flat + ('transportation',), ARTERIAL), None)] if t else []
        out += _children(src, x, y, 13, ('transportation',), LOCAL)
    else:
        out = [(_subset(t, ('water', 'boundary')), None)] if t else []
        out += _children(src, x, y, 14, ('transportation', 'waterway'), None)
    return out


# ---- workers: each process keeps its own read-only connections ----
_SRCS = []


def _init_worker(paths):
    global _SRCS
    _SRCS = [Src(p) for p in paths]


def _make_record(job):
    block, z, x, y, mode = job
    sources = []
    for src in _SRCS:
        if block == 'b1' and z == 12:
            sources += z12_sources(src, x, y, mode)
        else:
            t = src.tile(z, x, y)
            if t:
                sources.append((t, None))
    raw = build_tile(sources, PROFILE[(block, None if block == 'b2' else z)])
    return (x, y), gz(raw) if raw else None


def check_name(name):
    slug = re.sub(r'[^A-Za-z0-9_-]+', '-', name).strip('-')
    if not slug:
        raise ValueError(f"unusable map name: {name!r}")
    return slug[:48]


def check_code(code):
    # exactly 3 ASCII characters: any other length would shift every offset of the header
    if not re.fullmatch(r'[A-Z0-9]{3}', code or ''):
        raise ValueError(f"map code must be 3 characters A-Z/0-9, got {code!r}")
    return code


def build(src_path, out_dir, name, code, bounds, log=print, z12_mode='native',
          neighbours=(), workers=None, progress=None):
    """Write the .dat and return its path. The file only gets its final name once it is
    complete and has been read back successfully."""
    if z12_mode not in DETAIL_MODES:
        raise ValueError(f"unknown detail mode {z12_mode!r}")
    name, code, bounds = check_name(name), check_code(code), check_bounds(bounds)
    paths = [str(src_path), *map(str, neighbours)]
    bb = {z: bbox_for(bounds, z) for z in (9, 10, 11, 12, 14)}
    plan = [('b1', (9, 12)), ('b2', (9, 10, 11, 12)), ('b3', (14,))]
    src = Src(src_path)
    cells = {z: src.cells(z, bb[z]) for z in bb}
    src.close()
    total = sum(len(cells[z]) for _, zs in plan for z in zs)
    if not cells[12]:
        raise ValueError("no map data inside these bounds")
    if workers is None:
        workers = max(1, min(8, (os.cpu_count() or 2)))
    if total < PARALLEL_MIN_CELLS:
        workers = 1

    x0, x1, y0, y1 = bb[9]
    path = Path(out_dir) / f"{x0}-{y0}-{x1}-{y1}-{name}.dat"
    part = path.with_suffix('.part')
    pool = None
    done = 0
    try:
        if workers > 1:
            # spawn, not fork: the desktop app is multi-threaded (Qt)
            pool = multiprocessing.get_context('spawn').Pool(workers, _init_worker, (paths,))
        else:
            _init_worker(paths)
        with open(part, 'wb') as f:
            head = bytearray(50)
            head[0:6] = b'P' + code.encode('ascii') + b'00'
            f.write(head)
            offsets = []
            for block, zooms in plan:
                bstart = f.tell()
                offsets.append(bstart)
                bhdr = bytearray(80)
                f.write(bhdr)
                for z in zooms:
                    struct.pack_into('<I', bhdr, 36 + 4 * (z - 9), f.tell() - bstart)
                    jobs = [(block, z, x, y, z12_mode) for x, y in cells[z]]
                    recs = pool.imap(_make_record, jobs, chunksize=32) if pool else map(_make_record, jobs)

                    def counted(it):
                        nonlocal done
                        for r in it:
                            done += 1
                            if progress and done % 200 == 0:
                                progress(done / total)
                            yield r
                    n = write_section(f, z, bb[z], counted(recs))
                    log(f"  {block} z{z}: {n} tiles")
                end = f.tell()
                f.seek(bstart)
                f.write(bhdr)
                f.seek(end)
            struct.pack_into('<IIII', head, 6, 1, *offsets)
            f.seek(0)
            f.write(head)
            f.flush()
            os.fsync(f.fileno())
        bryton_dat.validate(part)
        os.replace(part, path)
    finally:
        if pool:
            pool.terminate()
            pool.join()
        for s in _SRCS:
            s.close()
        _SRCS.clear()
        part.unlink(missing_ok=True)
    return str(path)


if __name__ == '__main__':
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mbtiles')
    ap.add_argument('--out', default='.')
    ap.add_argument('--name', required=True)
    ap.add_argument('--code', required=True, help='3 characters after P, e.g. CTW')
    ap.add_argument('--bounds', required=True, help='w,s,e,n in degrees')
    ap.add_argument('--z12', default='native', choices=DETAIL_MODES)
    ap.add_argument('--neighbour', action='append', default=[], help='mbtiles used to complete border tiles')
    ap.add_argument('--workers', type=int)
    a = ap.parse_args()
    print(build(a.mbtiles, a.out, a.name, a.code, a.bounds.split(','), z12_mode=a.z12,
                neighbours=a.neighbour, workers=a.workers))
