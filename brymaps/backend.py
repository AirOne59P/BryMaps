"""BryMaps backend: exposes core.py to QML as a single `Backend` QObject.

All long work runs on one worker thread at a time and reports through signals.
"""
import threading
from pathlib import Path

from PySide6.QtCore import QObject, Signal, Slot, Property

import core


class Backend(QObject):
    logLine = Signal(str)
    busyChanged = Signal()
    deviceChanged = Signal()
    progress = Signal(float)          # 0..1, -1 = indeterminate
    regionsLoaded = Signal("QVariantList")
    buildFinished = Signal(bool, str)  # ok, message
    mapBuilt = Signal(str, str)        # path of the .dat, date of its OSM data

    def __init__(self):
        super().__init__()
        self._busy = False
        self._lock = threading.Lock()
        self._device = None
        self._model = ""
        self._layout = ""
        self._regions = []
        threading.Thread(target=self._load_regions, daemon=True).start()
        self.refresh_device()

    # ---- properties ----
    def _get_busy(self):
        return self._busy
    busy = Property(bool, _get_busy, notify=busyChanged)

    def _get_device(self):
        return str(self._device) if self._device else ""
    devicePath = Property(str, _get_device, notify=deviceChanged)

    def _get_model(self):
        return self._model
    deviceModel = Property(str, _get_model, notify=deviceChanged)

    def _get_layout(self):
        return self._layout
    deviceLayout = Property(str, _get_layout, notify=deviceChanged)

    def _log(self, msg):
        self.logLine.emit(msg.rstrip())

    def _start(self, what, job):
        """Run job() on a worker thread, unless one is already running (checked before the
        thread starts, so a double-click cannot launch two builds into the same files)."""
        if not self._lock.acquire(blocking=False):
            return

        def work():
            self.progress.emit(-1)
            try:
                self.buildFinished.emit(True, job())
            except Exception as e:
                self._log(f"{what} failed: {e}")
                self.buildFinished.emit(False, str(e).splitlines()[0] if str(e) else type(e).__name__)
            finally:
                self.progress.emit(0)
                self._busy = False
                self._lock.release()
                self.busyChanged.emit()
        self._busy = True
        self.busyChanged.emit()
        threading.Thread(target=work, daemon=True).start()

    # ---- regions ----
    def _load_regions(self):
        # bundled or cached list first, so the screen is never empty, then the online refresh
        for refresh in (False, True):
            regions = core.load_regions(self._log, refresh)
            if regions and regions != self._regions:
                self._regions = regions
                self.regionsLoaded.emit(regions)
                self._log(f"{len(regions)} regions available")
        if not self._regions:
            self._log("No region list available - check your internet connection")

    @Slot(result="QVariantList")
    def regions(self):
        return self._regions

    # ---- device ----
    @Slot()
    def refresh_device(self):
        self._device = core.find_device()
        self._model = core.read_model(self._device) if self._device else ""
        self._layout = (core.device_layout(self._device) or "") if self._device else ""
        self.deviceChanged.emit()
        if self._device:
            self._log(f"Device found at {self._device}" + (f" - {self._model}" if self._model else ""))

    def _need_device(self):
        if not self._device or not core.is_device(self._device):
            raise RuntimeError("No Bryton connected")
        return self._device

    @Slot(str)
    def backup_device(self, dest_dir):
        self._start("Backup", lambda: f"Backup saved to {core.backup(self._need_device(), dest_dir, self._log)}")

    @Slot(str)
    def install_to_device(self, dat_path):
        def job():
            core.install(dat_path, self._need_device(), self._log)
            return "Installed to device - eject before unplugging"
        self._start("Install", job)

    # ---- build ----
    @Slot(str, "QVariantList", str, str, str)
    def build_region(self, region_id, neighbours, dest, layout, detail):
        def job():
            by_id = {r["id"]: r for r in self._regions}
            try:
                todo = [by_id[i] for i in [region_id, *neighbours]]
            except KeyError as e:
                raise RuntimeError(f"Unknown region {e}") from None
            path, date = core.build_map(todo, dest or str(core.app_cache() / "maps"), detail=detail, layout=layout,
                                        log=self._log, progress=self.progress.emit)
            self.mapBuilt.emit(path, date)
            return f"Built {Path(path).name} (OSM data: {date or 'unknown date'})"
        self._start("Build", job)
