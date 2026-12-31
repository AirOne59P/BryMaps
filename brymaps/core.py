"""BryMaps core: everything that touches the network, the disk or the device. No Qt here, so the
desktop app and the command line share exactly the same (tested) code."""
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path


def res_base() -> Path:
    # bundled (PyInstaller) resources live under sys._MEIPASS; source layout is repo root
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent


DATA = res_base() / "data"
sys.path.insert(0, str(res_base() / "engine"))
import bryton_build  # noqa: E402
import bryton_dat  # noqa: E402

GEOFABRIK_INDEX = "https://download.geofabrik.de/index-v1.json"
# Pinned on purpose: "latest" is code we would run without having seen it, and it already broke
# the app once (Planetiler 0.11+ needs Java 25). Bump version and hash together.
PLANETILER_VERSION = "0.10.2"
PLANETILER_URL = f"https://github.com/onthegomap/planetiler/releases/download/v{PLANETILER_VERSION}/planetiler.jar"
PLANETILER_SHA256 = "f310bd0413e2e4512b27f4046d418664e8e1d3bf31603c2a70e23de06c167e4d"
JAVA_MIN = 21
LAYERS = "transportation,water,waterway,boundary,place"   # all the device can draw
PBF_MAX_AGE = 14 * 86400


def app_cache() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    p = Path(base) / "brymaps"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---- java ----
def _java_major(exe):
    try:
        r = subprocess.run([exe, "-version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return 0
    m = re.search(r'version "(\d+)', r.stderr + r.stdout)
    return int(m.group(1)) if m else 0


def find_java() -> str:
    exe = "java.exe" if platform.system() == "Windows" else "java"
    cands = []
    if os.environ.get("JAVA_HOME"):
        cands.append(str(Path(os.environ["JAVA_HOME"]) / "bin" / exe))
    if shutil.which("java"):
        cands.append(shutil.which("java"))
    cands += [str(p) for p in sorted(Path("/usr/lib/jvm").glob("*/bin/java"))]
    for v in ("ProgramFiles", "ProgramW6432"):
        if os.environ.get(v):
            for vendor in ("Eclipse Adoptium", "Java", "Microsoft"):
                cands += [str(p) for p in (Path(os.environ[v]) / vendor).glob("*/bin/java.exe")]
    found = 0
    for c in dict.fromkeys(cands):
        major = _java_major(c)
        if major >= JAVA_MIN:
            return c
        found = max(found, major)
    raise RuntimeError(f"Java {JAVA_MIN} or newer is required "
                       + (f"(found Java {found})" if found else "(none found)")
                       + " - install it from https://adoptium.net")


def java_heap() -> str:
    """Half the RAM, between 2 and 16 GB (a fixed 4 GB is too much for some, too little for others)."""
    total = 0
    try:
        if platform.system() == "Windows":
            import ctypes

            class Mem(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong)] + [
                    (n, ctypes.c_ulonglong) for n in ("total", "avail", "tp", "ap", "tv", "av", "ae")]
            m = Mem()
            m.len = ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
                total = m.total
        else:
            total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError, AttributeError):
        pass
    return f"-Xmx{max(2, min(16, round(total / 2**30 / 2) or 4))}g"


# ---- downloads ----
def _hash(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def download(url, dest, algo=None, digest=None, progress=None):
    """Download to a .part file, check it, then rename: `dest` is always complete or absent."""
    if urllib.parse.urlsplit(url).scheme != "https":
        raise ValueError(f"refusing non-HTTPS download: {url}")
    dest = Path(dest)
    part = dest.with_name(dest.name + ".part")
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as f:
            size = int(r.headers.get("Content-Length") or 0)
            if size and shutil.disk_usage(dest.parent).free < size * 1.05:
                raise RuntimeError(f"not enough disk space for {dest.name} ({size / 1e9:.1f} GB)")
            got = 0
            while chunk := r.read(1 << 20):
                f.write(chunk)
                got += len(chunk)
                if progress and size:
                    progress(got / size)
        if size and got != size:
            raise RuntimeError(f"download of {dest.name} interrupted ({got} of {size} bytes)")
        if digest and _hash(part, algo) != digest.lower():
            raise RuntimeError(f"{dest.name}: checksum mismatch - file rejected")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def fetch_planetiler(log=print, progress=None):
    jar = app_cache() / f"planetiler-{PLANETILER_VERSION}.jar"
    if not jar.exists() or _hash(jar, "sha256") != PLANETILER_SHA256:
        log(f"Downloading Planetiler {PLANETILER_VERSION} (one-time, ~90 MB) ...")
        download(PLANETILER_URL, jar, "sha256", PLANETILER_SHA256, progress)
    return jar


def fetch_pbf(url, slug, log=print, progress=None):
    """OSM extract for a region, checked against the .md5 that the mirror publishes next to it."""
    pbf = app_cache() / "pbf" / f"{slug}.osm.pbf"
    pbf.parent.mkdir(parents=True, exist_ok=True)
    if pbf.exists() and pbf.stat().st_mtime > time.time() - PBF_MAX_AGE:
        log(f"Using OSM data already downloaded: {pbf.name}")
        return pbf
    try:
        with urllib.request.urlopen(url + ".md5", timeout=30) as r:
            m = re.match(r"[0-9a-fA-F]{32}", r.read(200).decode("ascii", "ignore"))
        md5 = m.group(0) if m else None
    except OSError:
        md5 = None
    if not md5:
        log("No checksum published for this file - only its size will be checked")
    log(f"Downloading OSM data: {url}")
    return download(url, pbf, "md5", md5, progress)


# ---- regions ----
def _bbox_of(geom):
    xs, ys = [], []

    def walk(c):
        if c and isinstance(c[0], (int, float)):
            xs.append(c[0])
            ys.append(c[1])
            return
        for x in c:
            walk(x)
    walk((geom or {}).get("coordinates", []))
    return [min(xs), min(ys), max(xs), max(ys)] if xs else None


def parse_index(text, sizes=None):
    sizes = sizes or {}
    regions, parents = [], set()
    host = urllib.parse.urlsplit(GEOFABRIK_INDEX).hostname
    for feat in json.loads(text)["features"]:
        p = feat["properties"]
        pbf = (p.get("urls") or {}).get("pbf")
        u = urllib.parse.urlsplit(pbf or "")
        if u.scheme != "https" or u.hostname != host:
            continue
        par = p.get("parent") or ""
        parents.add(par)
        regions.append({"id": p["id"], "name": p.get("name", p["id"]), "parent": par, "pbf": pbf,
                        "bbox": _bbox_of(feat.get("geometry")), "bytes": int(sizes.get(p["id"], 0))})
    for r in regions:
        r["hasChildren"] = r["id"] in parents
    regions.sort(key=lambda r: (r["parent"], r["name"]))
    return regions


def load_regions(log=print, refresh=True):
    try:
        sizes = json.loads((DATA / "geofabrik-sizes.json").read_text())
    except (OSError, ValueError):
        sizes = {}
    cache = app_cache() / "geofabrik-index.json"
    if refresh and (not cache.exists() or cache.stat().st_mtime < time.time() - 7 * 86400):
        try:
            tmp = cache.with_suffix(".new")
            download(GEOFABRIK_INDEX, tmp)
            if len(parse_index(tmp.read_text(encoding="utf-8"))) > 100:
                os.replace(tmp, cache)
            tmp.unlink(missing_ok=True)
        except Exception as e:
            log(f"Region list not refreshed ({e})")
    for src in (cache, DATA / "geofabrik-index.json"):
        try:
            regions = parse_index(src.read_text(encoding="utf-8"), sizes)
            if len(regions) > 100:
                return regions
        except (OSError, ValueError, KeyError):
            continue
    return []


def region_code(name):
    s = re.sub(r"[^A-Z]", "", (name or "").upper())
    return "C" + (s[:2] if len(s) >= 2 else "XX")


# ---- build ----
def run_planetiler(pbf, slug, log=print, bounds=None):
    out = app_cache() / "build" / f"{slug}.mbtiles"
    out.parent.mkdir(parents=True, exist_ok=True)
    stamp = out.with_suffix(".json")
    want = {"pbf": [Path(pbf).stat().st_size, int(Path(pbf).stat().st_mtime)],
            "planetiler": PLANETILER_VERSION, "bounds": list(bounds) if bounds else None}
    if out.exists() and stamp.exists() and json.loads(stamp.read_text()) == want:
        log(f"Using vector tiles already generated: {out.name}")
        return out
    java, jar = find_java(), fetch_planetiler(log)
    # shared base-data dir so the ~1.4 GB of Planetiler sources download once
    shared = app_cache() / "planetiler"
    shared.mkdir(exist_ok=True)
    part = out.with_name(f"{slug}.part.mbtiles")     # keep the previous tiles until these are complete
    cmd = [java, java_heap(), "-jar", str(jar), f"--osm-path={Path(pbf).resolve()}", f"--output={part}",
           "--download", "--force", f"--only_layers={LAYERS}"]
    if bounds:
        cmd.append("--bounds={},{},{},{}".format(*bounds))
    log("Generating vector tiles with Planetiler (first run downloads ~1.4 GB of base data) ...")
    p = subprocess.Popen(cmd, cwd=shared, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace", bufsize=1)
    last, cut = [], 0
    for line in p.stdout:
        if "Missing location for node" in line:      # way cut by the edge of the extract: harmless
            cut += 1
            continue
        s = re.sub(r"\x1b\[[0-9;]*m", "", line).rstrip()
        last = (last + [s])[-15:]
        if any(k in s for k in ("INF", "ERR", "Exception")) and "argument:" not in s:
            log(s[-160:])
    if p.wait() != 0:
        part.unlink(missing_ok=True)
        raise RuntimeError("Planetiler failed:\n" + "\n".join(last))
    if cut:
        log(f"{cut} warnings about ways cut at the edge of the extract (normal)")
    stamp.unlink(missing_ok=True)
    os.replace(part, out)
    stamp.write_text(json.dumps(want))
    return out


def osm_date(mbtiles):
    src = bryton_build.Src(mbtiles)
    try:
        return (src.meta("planetiler:osm:osmosisreplicationtime") or "")[:10]
    finally:
        src.close()


DETAILS = {"P00": bryton_build.DETAIL_MODES, "U01": ("full", "bike")}


def build_map(regions, dest, name=None, code=None, detail=None, bounds=None,
              log=print, progress=None, layout="P00"):
    """regions: [{id, name, pbf (URL or local path), bbox}]. The first one gives the map its name
    and extent, the others complete it. Returns (path of the .dat, date of the OSM data)."""
    detail = detail or DETAILS[layout][0]
    if detail not in DETAILS[layout]:
        raise ValueError(f"detail {detail!r} does not exist for {layout} maps "
                         f"(choose from {', '.join(DETAILS[layout])})")
    u01 = layout == "U01"
    tiles = []
    for r in regions:
        slug = bryton_build.check_name(r["id"])
        pbf = r["pbf"]
        pbf = fetch_pbf(pbf, slug, log, progress) if "://" in str(pbf) else Path(pbf)
        # Bound the rendering (some mirrors ship overseas territories in the same file), but to the
        # region rather than to this map: another extent then reuses the tiles already rendered.
        tiles.append(run_planetiler(pbf, slug, log, r["bbox"] or bounds))
    main = regions[0]
    bounds = bounds or main["bbox"]
    if not bounds:
        raise ValueError(f"{main['name']}: unknown extent, give explicit bounds")
    date = osm_date(tiles[0])
    log(f"Packing Bryton .dat (OSM data of {date or 'unknown date'}) ...")
    Path(dest).mkdir(parents=True, exist_ok=True)
    path = bryton_build.build(tiles[0], dest, name or main["id"].split("/")[-1],
                              code or region_code(main["name"]), bounds, log=log,
                              z12_mode="native" if u01 else detail, bike=detail == "bike",
                              layout=layout, fill=u01, neighbours=tiles[1:], progress=progress)
    return path, date


# ---- device ----
def has_maps(p) -> bool:
    try:
        return any((Path(p) / "MAP" / s).is_dir() for s in ("Preload", "Update"))
    except OSError:
        return False


def is_device(p) -> bool:
    """A Bryton has MAP/Preload or MAP/Update *and* something else of its own. A lone 'MAP' folder
    is not enough: C:\\Map exists on real PCs, and we later delete files under MAP/Data."""
    p = Path(p)
    try:
        return has_maps(p) and (
            any((p / "System" / f).is_file() for f in ("device.txt", "release.ini"))
            or any((p / d).is_dir() for d in ("Extra Files", "ExtraFiles"))   # GPX drop folder (manual)
            or p.name.upper().startswith("BRYTON"))                           # volume label
    except OSError:
        return False


def _candidates():
    system = platform.system()
    if system == "Windows":
        skip = os.environ.get("SystemDrive", "C:")[0].upper()
        yield from (Path(f"{d}:/") for d in "ABCDEFGHIJKLMNOPQRSTUVWXYZ" if d != skip)
        return
    user = os.environ.get("USER", "")
    roots = [Path("/Volumes")] if system == "Darwin" else [
        Path(f"/media/{user}"), Path("/media"), Path(f"/run/media/{user}"), Path("/run/media"), Path("/mnt")]
    for b in roots:
        try:
            yield from sorted(b.iterdir())
        except OSError:
            continue


def find_device():
    return next((p for p in _candidates() if is_device(p)), None)


def read_model(dev) -> str:
    for rel in ("System/device.txt", "System/release.ini"):
        try:
            for line in (Path(dev) / rel).read_text(errors="ignore").splitlines():
                k, _, v = line.partition("=")
                if k.strip().lower() == "model" and v.strip():
                    v = v.strip()
                    return v if v.lower().startswith("bryton") else f"Bryton {v}"
        except OSError:
            continue
    return ""


def map_layout(path):
    """"P00", "U01" or None if the file is not a known Bryton map."""
    try:
        with open(path, "rb") as f:
            h = f.read(6)
    except OSError:
        return None
    key = (h[:1] + h[4:6]).decode("latin-1")
    return key if key in bryton_build.LAYOUTS else None


def device_layout(dev):
    """Layout to build for this device: the one of the maps it already carries, Update first."""
    for s in ("Update", "Preload"):
        found = {map_layout(f) for f in (Path(dev) / "MAP" / s).glob("*.dat")} - {None}
        if found:
            return "U01" if "U01" in found else "P00"
    return None


def backup(dev, dest_dir, log=print):
    dest = Path(dest_dir) / f"bryton-map-backup-{time.strftime('%Y%m%d-%H%M%S')}"
    files = [f for s in ("Preload", "Update") for f in (Path(dev) / "MAP" / s).rglob("*") if f.is_file()]
    if not files:
        raise RuntimeError("no map found on the device - nothing to back up")
    need = sum(f.stat().st_size for f in files)
    if shutil.disk_usage(dest_dir).free < need:
        raise RuntimeError(f"not enough disk space for the backup ({need / 1e6:.0f} MB)")
    for f in files:
        rel = f.relative_to(Path(dev) / "MAP")
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        log(f"Backing up MAP/{rel.as_posix()} ...")
        shutil.copyfile(f, out)
        if _hash(f, "sha256") != _hash(out, "sha256"):
            raise RuntimeError(f"backup of {rel} does not match the original - try again")
    return dest


def install(dat, dev, log=print, trusted=False):
    """Check, copy, read back, then clear the device's render cache. A failed copy leaves the maps
    that were already there untouched. trusted: the user named the device explicitly."""
    dat, dev = Path(dat), Path(dev)
    if not (has_maps(dev) if trusted else is_device(dev)):
        raise RuntimeError(f"{dev} is not a Bryton device")
    bryton_dat.validate(dat)
    have, new = device_layout(dev), map_layout(dat)
    if have and have != new:
        raise RuntimeError(f"this map uses the {new} layout but the device's maps use {have} - "
                           "build it again for this device")
    up = dev / "MAP" / "Update"
    up.mkdir(exist_ok=True)
    dest = up / dat.name
    if not (dest.exists() and os.path.samefile(dat, dest)):
        free, need = shutil.disk_usage(up).free, dat.stat().st_size
        if free < need + (5 << 20):
            raise RuntimeError(f"not enough room on the device: {need / 1e6:.0f} MB needed, "
                               f"{free / 1e6:.0f} MB free - back up, then remove a map you no longer need")
        part = up / (dat.stem + ".part")
        try:
            with open(dat, "rb") as a, open(part, "wb") as b:
                shutil.copyfileobj(a, b, 1 << 20)
                b.flush()
                os.fsync(b.fileno())
            if _hash(dat, "sha256") != _hash(part, "sha256"):
                raise RuntimeError("the copy on the device is damaged - try again")
            os.replace(part, dest)
        finally:
            part.unlink(missing_ok=True)
    cache = dev / "MAP" / "Data"
    if cache.is_dir() and not cache.is_symlink():
        for f in cache.rglob("*"):
            if f.is_file() and not f.is_symlink():
                f.unlink()
    region = dat.stem.split("-", 4)[-1]
    for old in up.glob(f"*-{region}.dat"):
        if old.name != dat.name:
            log(f"Another map of the same region is still there: {old.name} - remove it once backed up")
    log(f"Installed {dat.name}")
    return dest
