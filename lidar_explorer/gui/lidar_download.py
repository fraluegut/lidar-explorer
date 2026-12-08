"""Asistente para descargar hojas PNOA-LiDAR del Centro de Descargas del CNIG.

El CNIG protege las descargas con reCAPTCHA y no ofrece una API pública, así que el
programa no descarga por su cuenta: abre la web oficial en un navegador integrado, la
persona busca su zona y pulsa «descargar» en cada hoja, y el programa recoge cada fichero
en la carpeta LiDAR, descomprime los ZIP y recalcula qué parte de la zona queda cubierta.
"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton, QSplitter,
    QVBoxLayout, QWidget,
)

from ..geo import BBox
from ..sources import laz_catalog

CNIG = "https://centrodedescargas.cnig.es/CentroDescargas/"
SERIES = {
    "3C": ("3ª cobertura (2022-…, 5 pt/m², 1×1 km)", CNIG + "lidar-tercera-cobertura"),
    "2C": ("2ª cobertura (2015-21, 0,5–2 pt/m², 2×2 km)", CNIG + "lidar-segunda-cobertura"),
}

_profile: QWebEngineProfile | None = None


def tile_keys(bbox: BBox, margin_deg: float = 0.6) -> list[tuple[int, list[str]]]:
    """Claves «X-Y» de las hojas de 1×1 km que tocan la zona, tal como aparecen en los
    nombres PNOA (p. ej. PNOA_2024_AND_765-4083_H29_NPC02.laz cubre X 765–766 km,
    Y 4082–4083 km: X = esquina izquierda, Y = esquina superior).

    Devuelve [(huso, claves)], primero el huso natural de la zona. Cerca de un límite de
    husos (cada 6°) se añade el vecino, por si la hoja se publicó en él."""
    import math

    from rasterio.warp import transform_bounds

    lon, lat = bbox.center
    zone = int((lon + 180) // 6) + 1
    zones = [zone]
    west_edge = (zone - 1) * 6 - 180
    if lon - west_edge < margin_deg:
        zones.append(zone - 1)
    elif west_edge + 6 - lon < margin_deg:
        zones.append(zone + 1)
    out = []
    for z in zones:
        epsg = (25800 if lat > 0 else 32700) + z
        l, b, r, t = transform_bounds("EPSG:4326", f"EPSG:{epsg}", *bbox.as_tuple())
        keys = [f"{x}-{y}" for y in range(math.ceil(t / 1000), math.floor(b / 1000), -1)
                for x in range(math.floor(l / 1000), math.ceil(r / 1000))]
        out.append((z, keys))
    return out


def cnig_profile() -> QWebEngineProfile:
    """Perfil persistente (cookies, licencia aceptada…) propio del asistente."""
    global _profile
    if _profile is None:
        _profile = QWebEngineProfile("cnig")
        _profile.setPersistentCookiesPolicy(QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies)
    return _profile


class _Page(QWebEnginePage):
    """Página que abre las ventanas emergentes (licencias, descargas) en diálogos propios."""

    def __init__(self, profile, owner):
        super().__init__(profile, owner)
        self._owner = owner

    def createWindow(self, _type):  # noqa: N802
        dlg = QDialog(self._owner)
        dlg.setWindowTitle("CNIG")
        dlg.resize(900, 650)
        v = QWebEngineView(dlg)
        v.setPage(_Page(self.profile(), dlg))
        QVBoxLayout(dlg).addWidget(v)
        dlg.show()
        return v.page()


class LidarDownloadDialog(QDialog):
    tilesChanged = Signal()

    def __init__(self, bbox: BBox | None, folder: Path, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Descargar LiDAR del CNIG")
        self.resize(1300, 860)
        self.bbox = bbox
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self._downloads: list[QWebEngineDownloadRequest] = []

        prof = cnig_profile()
        prof.downloadRequested.connect(self._on_download)
        self.view = QWebEngineView(self)
        self.view.setPage(_Page(prof, self))

        # ---- barra superior
        top = QWidget()
        tl = QVBoxLayout(top)
        tl.setContentsMargins(6, 6, 6, 0)
        if bbox:
            lon, lat = bbox.center
            self.coord_txt = f"{lat:.6f}, {lon:.6f}"
            zona = (f"Tu zona: centro <b>{self.coord_txt}</b> · {bbox.area_km2():.2f} km² "
                    f"(O {bbox.west:.5f}, S {bbox.south:.5f}, E {bbox.east:.5f}, N {bbox.north:.5f})")
        else:
            self.coord_txt = ""
            zona = "No hay zona seleccionada: búscala en la página del CNIG."
        info = QLabel(
            zona + "<br>1. En el mapa de la página busca tu zona (puedes pegar las coordenadas "
            "en el buscador) y pulsa <i>Buscar</i>. 2. En la lista, pulsa el icono de descarga de "
            "cada hoja que toque la zona (la 1ª vez pedirá aceptar la licencia). "
            f"3. Los ficheros se guardan solos en <b>{self.folder}</b>; aquí abajo verás cuánto "
            "de la zona queda cubierto. Si la 3ª cobertura aún no está publicada en tu zona, "
            "usa la 2ª.")
        info.setWordWrap(True)
        info.setTextFormat(Qt.TextFormat.RichText)
        tl.addWidget(info)
        self.keys_txt = ""
        if bbox:
            groups = tile_keys(bbox)
            self.keys_txt = " ".join(k for _, ks in groups for k in ks)
            lines = []
            for i, (huso, keys) in enumerate(groups):
                pre = "o, si no aparecen, en " if i else ""
                lines.append(f"{pre}huso {huso} (nombres con H{huso}): <b>{' · '.join(keys)}</b>")
            note = (" Tu zona está junto al límite entre husos: busca primero en el primero."
                    if len(groups) > 1 else "")
            note += (" Si una hoja aparece como NPC01 y NPC02, son la misma nube con dos "
                     "clasificaciones: basta con NPC02 (la más reciente).")
            kl = QLabel("Hojas de 1×1 km de tu zona: escribe cada clave en <i>Filtrar</i> (🔍) "
                        "de la lista de la página." + note + "<br>" + "<br>".join(lines))
            kl.setWordWrap(True)
            kl.setTextFormat(Qt.TextFormat.RichText)
            kl.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            tl.addWidget(kl)
        row = QHBoxLayout()
        for key, (name, url) in SERIES.items():
            b = QPushButton(name)
            b.clicked.connect(lambda _=False, u=url: self.view.load(QUrl(u)))
            row.addWidget(b)
        if self.coord_txt:
            bc = QPushButton("Copiar coordenadas")
            bc.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.coord_txt))
            row.addWidget(bc)
            bk = QPushButton("Copiar nombres de hojas")
            bk.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.keys_txt))
            row.addWidget(bk)
        b_reload = QPushButton("⟳ Recargar")
        b_reload.clicked.connect(self.view.reload)
        row.addWidget(b_reload)
        b_ext = QPushButton("Abrir en navegador externo")
        b_ext.setToolTip("Si la página no se ve aquí. Luego mueve los LAZ descargados a la carpeta LiDAR "
                         "o arrástralos a la lista de ficheros.")
        b_ext.clicked.connect(self._open_external)
        row.addWidget(b_ext)
        row.addStretch(1)
        self.lbl_load = QLabel("Cargando la web del CNIG…")
        row.addWidget(self.lbl_load)
        self.btn_done = QPushButton("Listo")
        self.btn_done.setStyleSheet("font-weight:bold;padding:4px 14px")
        self.btn_done.clicked.connect(self.accept)
        row.addWidget(self.btn_done)
        tl.addLayout(row)

        # ---- panel inferior: descargas y cobertura
        bottom = QWidget()
        bl = QVBoxLayout(bottom)
        bl.setContentsMargins(6, 0, 6, 6)
        self.lbl_cov = QLabel()
        self.lbl_cov.setWordWrap(True)
        self.lbl_cov.setStyleSheet("font-weight:bold")
        self.list = QListWidget()
        bl.addWidget(self.lbl_cov)
        bl.addWidget(self.list)

        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(self.view)
        split.addWidget(bottom)
        split.setSizes([700, 140])
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(top)
        lay.addWidget(split, 1)

        if self.coord_txt:
            QGuiApplication.clipboard().setText(self.coord_txt)
        self.view.loadStarted.connect(lambda: self._set_load("Cargando la web del CNIG…", "#555"))
        self.view.loadProgress.connect(lambda p: self._set_load(f"Cargando… {p} %", "#555"))
        self.view.loadFinished.connect(self._load_done)
        self.view.load(QUrl(SERIES["3C"][1]))
        self.refresh_coverage()

    def _set_load(self, txt: str, color: str):
        self.lbl_load.setText(txt)
        self.lbl_load.setStyleSheet(f"color:{color}")

    def _load_done(self, ok: bool):
        if ok:
            self._set_load("Página cargada", "#2e7d32")
        else:
            self._set_load("⚠ No se pudo cargar la web del CNIG: comprueba la conexión, pulsa "
                           "Recargar o ábrela en el navegador externo", "#c62828")

    def _open_external(self):
        from PySide6.QtGui import QDesktopServices
        QDesktopServices.openUrl(self.view.url() if not self.view.url().isEmpty() else QUrl(SERIES["3C"][1]))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    # ---------------------------------------------------------------- descargas
    def _on_download(self, d: QWebEngineDownloadRequest):
        if d.page() is not None and d.page().profile() is not cnig_profile():
            return
        d.setDownloadDirectory(str(self.folder))
        d.accept()
        self._downloads.append(d)
        it = QListWidgetItem(f"⬇ {d.downloadFileName()} …")
        self.list.insertItem(0, it)

        def upd():
            tot = d.totalBytes()
            got = d.receivedBytes()
            pct = f"{got / tot:.0%}" if tot > 0 else f"{got / 1e6:.0f} MB"
            it.setText(f"⬇ {d.downloadFileName()}  {pct}")

        def fin():
            if d.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                it.setText(f"✔ {d.downloadFileName()}  ({d.receivedBytes() / 1e6:.0f} MB)")
                self.refresh_coverage()
                self.tilesChanged.emit()
            else:
                it.setText(f"✖ {d.downloadFileName()}  ({d.interruptReasonString() or 'cancelada'})")

        d.receivedBytesChanged.connect(upd)
        d.isFinishedChanged.connect(fin)

    def refresh_coverage(self):
        tiles = laz_catalog.scan(self.folder)
        if self.bbox is None:
            self.lbl_cov.setText(f"{len(tiles)} hojas en la carpeta.")
            return
        from ..geo import utm_epsg
        cov = laz_catalog.coverage(self.bbox, tiles, utm_epsg(*self.bbox.center))
        self.lbl_cov.setText(cov.summary())
        color = "#2e7d32" if cov.fraction >= 0.98 else "#ef6c00" if cov.tiles else "#c62828"
        self.lbl_cov.setStyleSheet(f"font-weight:bold;color:{color}")

    def done(self, r):  # noqa: D401 - desconecta al cerrar
        try:
            cnig_profile().downloadRequested.disconnect(self._on_download)
        except (RuntimeError, TypeError):
            pass
        super().done(r)
