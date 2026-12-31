"""Reader for Bryton Aero 60 / Rider 450 MAP .dat containers (magic 'P?xx00' or 'U?xx01')."""
import mmap
import struct
import zlib
from dataclasses import dataclass, field

EMPTY = 0xFFFFFFFF


@dataclass
class Section:
    offset: int
    zoom: int
    xmin: int
    xmax: int
    ymin: int
    ymax: int
    data_offset: int
    raw_header: bytes
    table: list = field(repr=False, default_factory=list)

    @property
    def width(self):
        return self.xmax - self.xmin + 1

    @property
    def height(self):
        return self.ymax - self.ymin + 1

    @property
    def data_base(self):
        return self.offset + self.data_offset


@dataclass
class Block:
    offset: int
    raw_header: bytes
    section_offsets: dict  # zoom -> relative offset
    sections: dict = field(default_factory=dict)


def parse_section(buf, off):
    if bytes(buf[off:off + 6]) != b'BRYTON':
        raise ValueError(f"not a Bryton map: no section at offset {off}")
    ver, zoom = struct.unpack_from('<HH', buf, off + 6)
    xmin, xmax, ymin, ymax = struct.unpack_from('<IIII', buf, off + 16)
    data_offset = struct.unpack_from('<I', buf, off + 34)[0]
    s = Section(off, zoom, xmin, xmax, ymin, ymax, data_offset, bytes(buf[off:off + 100]))
    n = s.width * s.height
    if xmax < xmin or ymax < ymin or data_offset != 100 + 4 * n or off + data_offset > len(buf):
        raise ValueError(f"corrupt section header at offset {off}")
    s.table = list(struct.unpack_from(f'<{n}I', buf, off + 100))
    return s


def parse(buf):
    magic = bytes(buf[:6])
    if len(buf) < 50 or (magic[:1], magic[4:6]) not in ((b'P', b'00'), (b'U', b'01')):
        raise ValueError("not a Bryton map: bad file header")
    ver, b1, b2, b3 = struct.unpack_from('<IIII', buf, 6)
    blocks = []
    for boff in (b1, b2, b3):
        if boff + 80 > len(buf):
            raise ValueError("corrupt map: block outside the file")
        slots = struct.unpack_from('<11I', buf, boff + 36)
        so = {9 + i: v for i, v in enumerate(slots) if v}
        blk = Block(boff, bytes(buf[boff:boff + 80]), so)
        for z, rel in so.items():
            sec = parse_section(buf, boff + rel)
            if sec.zoom != z:
                raise ValueError(f"corrupt map: zoom {sec.zoom} stored in slot {z}")
            blk.sections[z] = sec
        blocks.append(blk)
    return magic, blocks


def cell_index(sec, x, y):
    # column-major, TMS y; verified against Planetiler geometry for Lille z12
    return (x - sec.xmin) * sec.height + (y - sec.ymin)


def record(buf, sec, i):
    v = sec.table[i]
    if v == EMPTY:
        return None
    p = sec.data_base + v
    ln = struct.unpack_from('<I', buf, p)[0]
    return p, ln, bytes(buf[p + 4:p + 4 + ln])


def validate(path):
    """Read a whole .dat back: every index entry must point at an intact gzip record.

    Returns {(block, zoom): tile count}; raises ValueError on the first problem.
    """
    counts = {}
    with open(path, 'rb') as f:
        try:
            buf = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        except ValueError:
            raise ValueError("empty map file") from None
        with buf:
            try:
                _, blocks = parse(buf)
                for bi, blk in enumerate(blocks, 1):
                    for z, sec in blk.sections.items():
                        n = 0
                        for v in sec.table:
                            if v == EMPTY:
                                continue
                            p = sec.data_base + v
                            ln = struct.unpack_from('<I', buf, p)[0]
                            if p + 6 + ln > len(buf):
                                raise ValueError(f"corrupt map: truncated tile (block {bi}, z{z})")
                            d = zlib.decompressobj(31)
                            d.decompress(buf[p + 4:p + 4 + ln])
                            if not d.eof:
                                raise ValueError(f"corrupt map: incomplete tile (block {bi}, z{z})")
                            n += 1
                        counts[(bi, z)] = n
            except (struct.error, zlib.error) as e:
                raise ValueError(f"corrupt map: {e}") from None
    return counts
