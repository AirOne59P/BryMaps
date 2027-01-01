# Changelog

## 0.2.0 (unreleased)

Written with Claude Opus 5.6.

Tested on hardware: France and Belgium maps (`U??01`, full detail) on a Rider 450, on the road while
following a track. The map follows the position. The track arrows sometimes vanish for a few
seconds; they already did with the factory maps.

Not tested: dense city centres, the "Cycling" detail on a device, the desktop app on Windows, and
Aero 60 hardware. For the Aero 60, default settings write the same bytes as 0.1.0 on the test area
(no pond or dock in it).

### Rider 450
- New `U??01` map layout, read from the factory maps of a Rider 450: roads and paths at z14, water
  and borders at z12. 0.1.0 only knew the Aero 60 layout.
- The layout follows the maps on the connected device; installing the wrong one is refused.
- Lines and polygons are cut to the size found in factory maps; neighbours fill the rectangle.
- "Cycling" detail without pavements, stairs and car park aisles.

### Fixed
- Builds failed with Java 21: the app always fetched the latest Planetiler, which now needs
  Java 25. Planetiler is pinned to 0.10.2 and Java's version is checked up front.
- "Install last build to device" failed when the map had been built straight onto the device (the
  default), and the render cache was then never cleared.
- The region list could stay empty at start-up (signal sent before the window was listening).
- A map code that is not exactly 3 characters produced an unreadable file.
- An interrupted download was kept and reused.
- A double-click could start two builds into the same files.
- Ponds and docks were missing: current OpenMapTiles no longer files them under `lake`.

### Security
- Windows: any drive with a `MAP` folder was taken for the device, `C:\Map` included, and files
  under `MAP\Data` were then deleted. The system drive is skipped and a Bryton marker is required.
- Planetiler is checked by SHA-256 before it runs; OSM extracts by their published MD5.
- Downloads are HTTPS only; region URLs must point to Geofabrik; names cannot leave the folder.
- CI actions pinned by commit, read-only token by default, SHA256SUMS in releases.

### Added
- Border completion with neighbouring regions, `service` detail level, command line.
- Maps are fully read back before they get their final name; copies and backups are compared.
- Free-space checks, date of the OSM data, test suite.

### Faster
- France, packing step, 2 cores: 116 s -> 78 s, main process peak memory 1168 MB -> 397 MB.
- Planetiler only renders the 5 layers the device can draw.
