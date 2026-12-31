import hashlib
import io
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

import bryton_build as bb
import core
from conftest import BOUNDS

QUIET = lambda *_: None  # noqa: E731


@pytest.fixture(autouse=True)
def cache(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))


@pytest.fixture
def dat(region, tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    return Path(bb.build(region(), out, "test", "CTT", BOUNDS, log=QUIET))


@pytest.fixture
def device(tmp_path):
    d = tmp_path / "BRYTON"
    for s in ("MAP/Preload", "MAP/Update", "MAP/Data/sub", "System"):
        (d / s).mkdir(parents=True)
    (d / "System/device.txt").write_text("[MODEL]\nModel=Rider450\n")
    (d / "MAP/Preload/old.dat").write_bytes(b"old map")
    (d / "MAP/Data/sub/render.bin").write_bytes(b"x")
    return d


class Response(io.BytesIO):
    def __init__(self, data, length=None):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data) if length is None else length)}


def serve(monkeypatch, files):
    def urlopen(url, timeout=None):
        if url not in files:
            raise OSError("404")
        return files[url]() if callable(files[url]) else Response(files[url])
    monkeypatch.setattr(core.urllib.request, "urlopen", urlopen)


def test_download_rejects_bad_checksum_and_truncation(tmp_path, monkeypatch):
    f = tmp_path / "f"
    serve(monkeypatch, {"https://h/a": b"abc", "https://h/t": lambda: Response(b"ab", 3)})
    with pytest.raises(RuntimeError, match="checksum"):
        core.download("https://h/a", f, "sha256", "0" * 64)
    with pytest.raises(RuntimeError, match="interrupted"):
        core.download("https://h/t", f)
    assert not f.exists() and not (tmp_path / "f.part").exists()
    core.download("https://h/a", f, "sha256", hashlib.sha256(b"abc").hexdigest())
    assert f.read_bytes() == b"abc"


def test_download_refuses_plain_http(tmp_path):
    for u in ("http://h/a", "file:///etc/passwd"):
        with pytest.raises(ValueError):
            core.download(u, tmp_path / "f")


def test_tampered_planetiler_is_never_kept(monkeypatch):
    serve(monkeypatch, {core.PLANETILER_URL: b"malware"})
    jar = core.app_cache() / f"planetiler-{core.PLANETILER_VERSION}.jar"
    jar.write_bytes(b"truncated by a previous run")
    with pytest.raises(RuntimeError, match="checksum"):
        core.fetch_planetiler(QUIET)


def test_pbf_is_checked_against_published_md5(monkeypatch):
    u = "https://h/r.osm.pbf"
    serve(monkeypatch, {u: b"data", u + ".md5": b"0" * 32 + b"  r.osm.pbf"})
    with pytest.raises(RuntimeError, match="checksum"):
        core.fetch_pbf(u, "r", QUIET)


def test_index_entries_from_other_hosts_are_ignored():
    f = lambda i, u: {"properties": {"id": i, "name": i, "urls": {"pbf": u}}, "geometry": None}  # noqa: E731
    text = json.dumps({"features": [f("ok", "https://download.geofabrik.de/ok.pbf"),
                                    f("evil", "https://evil.example/x.pbf"),
                                    f("plain", "http://download.geofabrik.de/x.pbf")]})
    assert [r["id"] for r in core.parse_index(text)] == ["ok"]


def test_bundled_region_list():
    r = {x["id"]: x for x in core.load_regions(QUIET, refresh=False)}
    assert r["belgium"]["bbox"] and r["france"]["hasChildren"]


def test_old_java_is_reported(monkeypatch):
    monkeypatch.setattr(core.shutil, "which", lambda _: "/usr/bin/java")
    monkeypatch.setattr(core, "_java_major", lambda _: 17)
    with pytest.raises(RuntimeError, match="found Java 17"):
        core.find_java()


def test_plain_map_folder_is_not_a_device(tmp_path, device):
    pc = tmp_path / "pc"
    (pc / "MAP/Update").mkdir(parents=True)
    assert not core.is_device(pc)
    assert core.is_device(device)
    assert core.read_model(device) == "Bryton Rider450"


def test_windows_system_drive_is_never_scanned(monkeypatch):
    monkeypatch.setattr(core.platform, "system", lambda: "Windows")
    monkeypatch.setenv("SystemDrive", "C:")
    assert not any(str(p).upper().startswith("C:") for p in core._candidates())


def test_install(dat, device):
    out = core.install(dat, device, QUIET)
    assert out.read_bytes() == dat.read_bytes()
    assert not (device / "MAP/Data/sub/render.bin").exists()
    assert (device / "MAP/Preload/old.dat").read_bytes() == b"old map"


def test_install_of_a_map_built_on_the_device(dat, device):
    there = device / "MAP/Update" / dat.name
    shutil.move(dat, there)
    core.install(there, device, QUIET)       # used to fail with SameFileError, cache never cleared
    assert there.exists() and not (device / "MAP/Data/sub/render.bin").exists()


def test_install_refuses_damaged_map_or_full_device(dat, device, tmp_path, monkeypatch):
    bad = tmp_path / "bad.dat"
    bad.write_bytes(dat.read_bytes()[:-500])
    with pytest.raises(ValueError):
        core.install(bad, device, QUIET)
    monkeypatch.setattr(core.shutil, "disk_usage", lambda _: SimpleNamespace(free=1000))
    with pytest.raises(RuntimeError, match="not enough room"):
        core.install(dat, device, QUIET)
    assert (device / "MAP/Data/sub/render.bin").exists()
    assert list((device / "MAP/Update").iterdir()) == []


def test_backup(device, tmp_path):
    dest = core.backup(device, tmp_path, QUIET)
    assert (dest / "Preload/old.dat").read_bytes() == b"old map"
    shutil.rmtree(device / "MAP/Preload")
    with pytest.raises(RuntimeError, match="nothing to back up"):
        core.backup(device, tmp_path, QUIET)


def test_double_click_starts_one_job(monkeypatch):
    pytest.importorskip("PySide6")
    import threading
    import backend
    monkeypatch.setattr(backend.Backend, "_load_regions", lambda self: None)
    b, gate, n = backend.Backend(), threading.Event(), []
    for _ in range(2):
        b._start("x", lambda: n.append(1) or str(gate.wait(5)))
    gate.set()
    assert b._lock.acquire(timeout=5) and n == [1]


def test_layout_follows_the_device(region, dat, device, tmp_path):
    out = tmp_path / "u"
    out.mkdir()
    u = Path(bb.build(region("u.mbtiles"), out, "test", "CTT", BOUNDS, log=QUIET, layout="U01"))
    assert (core.map_layout(dat), core.map_layout(u), core.map_layout(device / "MAP/Preload/old.dat")) == ("P00", "U01", None)
    assert core.device_layout(device) is None
    core.install(u, device, QUIET)
    assert core.device_layout(device) == "U01"
    with pytest.raises(RuntimeError, match="layout"):
        core.install(dat, device, QUIET)


def test_unknown_detail_for_a_layout_is_refused(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        core.build_map([], tmp_path, detail="z13", layout="U01")


def test_install_points_at_an_older_map_of_the_same_region(dat, device):
    (device / "MAP/Update/1-1-2-2-test.dat").write_bytes(b"x")
    seen = []
    core.install(dat, device, seen.append)
    assert any("1-1-2-2-test.dat" in s for s in seen)


def test_other_bounds_reuse_rendered_tiles_and_failures_keep_them(tmp_path, monkeypatch):
    pbf = tmp_path / "r.osm.pbf"
    pbf.write_bytes(b"osm")
    runs, code = [], [0]

    def popen(cmd, **k):
        out = next(a.split("=", 1)[1] for a in cmd if a.startswith("--output="))
        Path(out).write_bytes(b"tiles %d" % len(runs))
        runs.append(cmd)
        return SimpleNamespace(stdout=[], wait=lambda: code[0])
    monkeypatch.setattr(core.subprocess, "Popen", popen)
    monkeypatch.setattr(core, "find_java", lambda: "java")
    monkeypatch.setattr(core, "fetch_planetiler", lambda *a: "jar")
    out = core.run_planetiler(pbf, "r", QUIET, (0, 0, 1, 1))
    assert core.run_planetiler(pbf, "r", QUIET, (0, 0, 1, 1)) == out and len(runs) == 1
    code[0] = 1
    with pytest.raises(RuntimeError):
        core.run_planetiler(pbf, "r", QUIET, (0, 0, 2, 2))
    assert out.read_bytes() == b"tiles 0" and len(list(out.parent.glob("r*mbtiles"))) == 1
