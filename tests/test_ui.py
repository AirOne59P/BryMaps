import os
from pathlib import Path

import pytest

pytest.importorskip("PySide6.QtQuick")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QT_QUICK_BACKEND", "software")


def test_region_list_is_shown_even_if_loaded_before_the_window(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    from PySide6.QtCore import QUrl
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtQml import QQmlApplicationEngine
    import backend
    import core
    monkeypatch.setattr(backend.Backend, "_load_regions", lambda self: None)
    app = QGuiApplication.instance() or QGuiApplication(["brymaps"])
    app.setOrganizationName("BryMaps")
    app.setApplicationName("BryMaps")
    b = backend.Backend()
    b._regions = core.load_regions(lambda s: None, refresh=False)
    qml = Path(backend.__file__).parent / "qml"
    engine = QQmlApplicationEngine()
    warnings = []
    engine.warnings.connect(lambda ws: warnings.extend(w.toString() for w in ws))
    engine.addImportPath(str(qml))
    engine.rootContext().setContextProperty("Backend", b)
    engine.load(QUrl.fromLocalFile(str(qml / "Main.qml")))
    assert engine.rootObjects(), warnings
    shown = engine.rootObjects()[0].property("allRegions")
    shown = shown.toVariant() if hasattr(shown, "toVariant") else shown
    assert len(shown) == len(b._regions) > 100
    assert not warnings
