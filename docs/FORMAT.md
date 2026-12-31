# Bryton Aero 60 / Rider 450 map container format

Reverse-engineered by round-tripping the device's own map files: BryMaps can unpack every
`.dat` on a device and repack it **byte-for-byte identically** (verified on the factory
Taiwan, New Zealand and South Africa maps), which is the proof the format below is correct.

Two layouts are known. Both share the container, index and tile encoding described below:

| | `P??00` | `U??01` |
|---|---|---|
| seen on | Aero 60 | Rider 450 (France, Belgium, built October 2018) |
| version word at offset 6 | `0x0001` | `0x0101` |
| block 1 | z9 + z12: roads, water, borders | z9 + **z14**: `transportation` only |
| block 2 | z9-z12: places | z9-z12: places |
| block 3 | z14: paths and tracks | **z12**: `water`, `waterway`, `boundary` |

The first letter may stand for Preload / Update; that is a guess. BryMaps builds the layout of the
maps already on the connected device and refuses to install the other one.

In `U??01` maps every z14 road carries `ramp` and `oneway`, even when 0. In the 956 factory tiles
examined, no line exceeds 122 points (29 at z9) and no polygon 250. Planetiler merges the roads of a
tile into features of several thousand points, so BryMaps cuts them back to that size. Factory maps
also fill their whole bounding rectangle, neighbouring countries included: overlapping maps then
agree. BryMaps does the same with the neighbouring regions you select.

## File layout

Maps live in `MAP/Preload/` and `MAP/Update/`, named `{xmin}-{ymin}-{xmax}-{ymax}-{name}.dat`
where the four numbers are the **zoom-9 tile bounding box** (Web Mercator, TMS Y).

```
offset 0   6   "P" + <2-char region code> + "00"     e.g. "PCTW00" (Taiwan)
       6   u32  version (1)
      10   u32  offset of block 1  (base map)
      14   u32  offset of block 2  (place labels)
      18   u32  offset of block 3  (paths / tracks)
```

Each **block** is an 80-byte header; at `+36` an array of `u32` zoom slots, one per zoom level
starting at z9 (`slot[z-9]`), giving the byte offset (relative to the block) of that zoom's
**section**, or 0 if absent.

For `P??00`:

- block 1: z9 (major roads) + z12 (all roads) — the base map
- block 2: z9–z12 — `place` labels
- block 3: z14 — `path` / `track`

## Section

```
offset 0    6   "BRYTON"
       6    u16 version (1)
       8    u16 zoom
      10    u32 1
      14    u16 0
      16    u32 xmin, xmax, ymin, ymax   (tile bbox at this zoom)
      32    u8  4, u8 4
      34    u32 dataOffset = 100 + 4*cellCount
     100    u32[cellCount] index table   (see below)
  dataOffset  packed tile records
```

`cellCount = (xmax-xmin+1) * (ymax-ymin+1)`. The index table is **column-major**, TMS Y:

```
index = (x - xmin) * height + (y - ymin)
```

Value `0xFFFFFFFF` means empty cell. Otherwise it is the byte offset (relative to
`dataOffset`) of that tile's record:

```
u32 length
<gzip stream>          gzip: mtime = 0x5B76B000, XFL=02, OS=0xFF
u8 0, u8 0             two-byte trailer
```

## Tile payload

Each gzip stream decompresses to a **Mapbox Vector Tile v1**, extent 4096, in the
**OpenMapTiles** schema. The device uses only these layers/properties:

| layer | keys | notes |
|---|---|---|
| `transportation` | `class, subclass, ramp, oneway, brunnel, layer, service, level, indoor` | classes vary by zoom |
| `water` | `class` | ocean / lake / river polygons |
| `waterway` | `class, name, brunnel` | rivers / canals |
| `boundary` | `admin_level, disputed, maritime` | admin_level ≤ 6 |
| `place` | `name, rank, class, capital, iso_a2` | block 2 only |

Integer properties are encoded as protobuf `int_value` (not `sint_value` — this matters; the
device's own tiles use `int_value`).

`engine/bryton_build.py` produces exactly this from a Planetiler OpenMapTiles `.mbtiles`.

### z12 base-map density (`--detail`, `P??00` only)

- `native` (default): Planetiler's own z12 tiles. Contains residential and unclassified streets,
  but **no `service` roads**, which OpenMapTiles only starts at z13. Lightest, renders fastest.
- `service`: `native` plus the service roads of the 4 z13 children (driveways and parking aisles
  stay out).
- `z13`: local streets and service roads both taken from the z13 children - denser geometry,
  ~1.3x the device's own vertex count.
- `z14`: all 16 z14 children at full detail - 2-3x the vertices, slow to render. Command line only.

### Water classes

Current OpenMapTiles splits `pond` and `dock` out of `lake`. The device's 2018 schema has no such
classes, so both are written back as `lake`; `swimming_pool` is dropped.

### Borders

Regional extracts stop at the border, so a tile crossed by it is half empty in both maps. Extra
sources complete the cells of the main region; features present in several sources are written once.
