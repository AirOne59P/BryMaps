# BryMaps

Fresh OpenStreetMap maps for **Bryton Aero 60** and **Rider 450** GPS cycling computers.

Bryton removed the map-download function from their tools and the old links don't work. If you have one of these units, the on-device map is
frozen at whatever shipped in 2018 — no new roads, no new paths. 
BryMaps rebuilds the exact
on-device map format from current OpenStreetMap data, so you can put an up-to-date map on the
device yourself.

- **Pick a country or region** from the free [Geofabrik](https://download.geofabrik.de)
  extract list (updated daily).
- **Build** a Bryton-format `.dat` map from current OSM data.
- **Back up** the maps already on your device before changing anything.
- **Install** the new map straight to the connected device.

Windows and Linux desktop app.

> Not affiliated with or endorsed by Bryton. OpenStreetMap data © OpenStreetMap contributors,
> ODbL. Use at your own risk — always keep the backup BryMaps makes.
> Vibecoded with Claude, tested on Aero 60 and Rider 450

## How it works

The Aero 60 / Rider 450 read a container format (`MAP/Preload/*.dat`, `MAP/Update/*.dat`) whose
tiles are standard [Mapbox Vector Tiles](https://github.com/mapbox/vector-tile-spec) in the
OpenMapTiles schema, gzipped and packed behind a small index. BryMaps:

1. downloads the OSM extract for the chosen region (Geofabrik) and checks its MD5,
2. renders current vector tiles with [Planetiler](https://github.com/onthegomap/planetiler)
   (pinned version, SHA-256 checked before it runs),
3. packs them into the Bryton container (`engine/bryton_build.py`), matching the device's own
   layer set (transportation / water / waterway / boundary / place) and zoom layout.

The container format and the build pipeline were reverse-engineered by round-tripping the
device's own map files byte-for-byte; see [docs/FORMAT.md](docs/FORMAT.md).

## Install (from source)

Requires Python 3.10+ and Java 21+ (for Planetiler, downloaded automatically on first build).

```bash
git clone https://github.com/skinnie/BryMaps
cd BryMaps
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python brymaps/main.py
```

Prebuilt Windows/Linux bundles are attached to each
[release](https://github.com/skinnie/BryMaps/releases).

## Usage

1. Plug the Bryton in over USB (it appears as a `BRYTON` USB drive). BryMaps detects it.
2. **Back up device maps to disk** first - every file is read back and compared.
3. Search and select a region (pick the smallest that covers where you ride - smaller is faster
   to build and quicker to load on the device).
   The map format follows the maps already on the device (Aero 60 and Rider 450 differ, see
   [docs/FORMAT.md](docs/FORMAT.md)). On a Rider 450, "Cycling" leaves out pavements and car parks.
4. Riding across a border? **Right-click the neighbouring regions**: they fill the border tiles,
   which are otherwise cut in half in both maps.
5. **Build this map**, then **Install last build to device**. The map is checked, copied, read
   back, and the device's render cache is cleared (as Bryton's own manual instructs). Eject
   before unplugging.

To go back to the original map, restore the folder from your backup.

## Command line

Same code, no window:

```bash
.venv/bin/python brymaps/cli.py list belg
.venv/bin/python brymaps/cli.py build belgium --with france --out .
.venv/bin/python brymaps/cli.py check 260-335-266-341-belgium.dat
.venv/bin/python brymaps/cli.py backup ~/bryton-backup
.venv/bin/python brymaps/cli.py install 260-335-266-341-belgium.dat
```

Without a connected device, choose the format with `--layout P00` (Aero 60) or `--layout U01`
(Rider 450). `--pbf` takes a file or a URL when Geofabrik is unreachable. Details for `P00`:
`native`, `service`, `z13`, `z14`; for `U01`: `full`, `bike`.

## Tests

```bash
.venv/bin/pip install pytest && .venv/bin/python -m pytest tests
```

## Credits

- Map data © OpenStreetMap contributors ([ODbL](https://www.openstreetmap.org/copyright))
- Region extracts by [Geofabrik](https://download.geofabrik.de)
- Vector tiles by [Planetiler](https://github.com/onthegomap/planetiler) /
  [OpenMapTiles](https://github.com/openmaptiles/openmaptiles) schema
- UI theme reused from the Sommet (ambit-app) desktop project

## License

MIT — see [LICENSE](LICENSE).
