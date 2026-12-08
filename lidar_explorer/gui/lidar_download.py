"""Asistente para descargar hojas PNOA-LiDAR del Centro de Descargas del CNIG.

El CNIG protege las descargas con reCAPTCHA y no ofrece una API pública, así que el
programa no descarga por su cuenta: abre la web oficial en un navegador integrado y la
persona pulsa «descargar». Lo que sí hace el asistente es guiar: lista las hojas de la zona
(verde = ya la tienes, rojo = falta), escribe la hoja elegida en el buscador de la web,
resalta la fila que hay que descargar, recoge el fichero en la carpeta LiDAR y pasa sola a
la siguiente hoja que falta.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWebEngineCore import QWebEngineDownloadRequest, QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QComboBox, QDialog, QHBoxLayout, QLabel, QListWidget, QListWidgetItem, QPushButton,
    QVBoxLayout, QWidget,
)

from ..geo import BBox, utm_epsg
from ..sources import laz_catalog

CNIG = "https://centrodedescargas.cnig.es/CentroDescargas/"
SERIES = {
    "3C": ("3ª cobertura (2022-…, 5 puntos/m²)", CNIG + "lidar-tercera-cobertura"),
    "2C": ("2ª cobertura (2015-21, 0,5–2 puntos/m²)", CNIG + "lidar-segunda-cobertura"),
}
SLOW_S = 90          # pasado este tiempo sin cargar, se ofrecen alternativas
SEARCH_TIMEOUT_S = 20

_profile: QWebEngineProfile | None = None

# la página se puede usar en cuanto existen el buscador y su botón, aunque reCAPTCHA y
# otros recursos de terceros sigan cargando (y retrasen o nunca den «carga terminada»)
_JS_READY = "!!(document.getElementById('keySearch') && document.getElementById('bFiltroArchSerie'))"

# lee los nombres de fichero de la tabla de resultados
_JS_ROWS = r"""(() => JSON.stringify([...document.querySelectorAll('table tbody tr')].map(r => {
  const c = r.querySelector('td[data-th=Nombre] div:last-child'); return c ? c.innerText.trim() : ''; })))()"""


def _js_search(text: str) -> str:
    return f"""(() => {{ const k = document.getElementById('keySearch');
      const b = document.getElementById('bFiltroArchSerie');
      if (!k || !b) return 'no';
      k.value = {json.dumps(text)}; k.dispatchEvent(new Event('input', {{bubbles: true}}));
      b.click(); return 'ok'; }})()"""


def _js_highlight(i: int) -> str:
    return f"""(() => {{ const rows = [...document.querySelectorAll('table tbody tr')];
      rows.forEach(r => {{ r.style.background = ''; r.style.outline = '';
        const t = r.querySelector('.lx-here'); if (t) t.remove(); }});
      const r = rows[{i}]; if (!r) return 'no';
      r.style.background = '#fff59d'; r.style.outline = '3px solid #f9a825';
      const cell = r.querySelector('td[data-th=Descargar]') || r.lastElementChild;
      const tag = document.createElement('div'); tag.className = 'lx-here';
      tag.textContent = '▲ pulsa aquí'; tag.style.cssText =
        'color:#c62828;font-weight:bold;font-size:13px;white-space:nowrap';
      cell.appendChild(tag);
      r.scrollIntoView({{block: 'center'}}); return 'ok'; }})()"""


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

    def __init__(self, bbox: BBox | None, folder: Path, parent=None, extra: list[str] | None = None):
        super().__init__(parent)
        self.setWindowTitle("Descargar LiDAR del CNIG")
        self.resize(1300, 860)
        self.bbox = bbox
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.extra = extra or []
        self.epsg = utm_epsg(*bbox.center) if bbox else 25830
        self.huso = self.epsg % 100
        self.series = "3C"
        self.loaded = False
        self.pending: str | None = None      # hoja a buscar cuando cargue la página
        self.current: str | None = None
        self._search: dict | None = None
        self._downloads: list[QWebEngineDownloadRequest] = []
        self._sheets: list[dict] = []

        prof = cnig_profile()
        prof.downloadRequested.connect(self._on_download)
        self.view = QWebEngineView(self)
        self.view.setPage(_Page(prof, self))

        # ---------------- panel izquierdo: pasos y hojas
        left = QWidget()
        left.setFixedWidth(330)
        ll = QVBoxLayout(left)
        steps = QLabel(
            "<b style='font-size:14px'>Cómo descargar</b><ol style='margin-left:-20px'>"
            "<li>Pulsa una hoja <span style='color:#c62828'><b>roja</b></span> de la lista "
            "(o <i>Siguiente</i>).</li>"
            "<li>En la web, pulsa el icono de descarga <b>⬇</b> de la fila "
            "<span style='background:#fff59d'>&nbsp;amarilla&nbsp;</span>.</li>"
            "<li>La primera vez, acepta la licencia.</li></ol>"
            "El fichero se guarda solo y la hoja se pone "
            "<span style='color:#2e7d32'><b>verde</b></span>. Luego sigue con la siguiente.")
        steps.setWordWrap(True)
        steps.setTextFormat(Qt.TextFormat.RichText)
        ll.addWidget(steps)
        self.list = QListWidget()
        self.list.setStyleSheet("QListWidget{font-size:14px} QListWidget::item{padding:5px}")
        self.list.itemClicked.connect(lambda it: self.search(it.data(Qt.ItemDataRole.UserRole)))
        ll.addWidget(self.list, 1)
        self.btn_next = QPushButton("Siguiente hoja que falta ▶")
        self.btn_next.setStyleSheet("font-weight:bold;padding:6px")
        self.btn_next.clicked.connect(self.search_next)
        ll.addWidget(self.btn_next)
        self.lbl_sum = QLabel()
        self.lbl_sum.setWordWrap(True)
        self.lbl_sum.setStyleSheet("font-weight:bold;font-size:13px")
        ll.addWidget(self.lbl_sum)
        self.lbl_status = QLabel()
        self.lbl_status.setWordWrap(True)
        self.lbl_status.setStyleSheet("color:#555")
        ll.addWidget(self.lbl_status)
        self.dl_list = QListWidget()
        self.dl_list.setMaximumHeight(110)
        ll.addWidget(self.dl_list)
        ser = QHBoxLayout()
        ser.addWidget(QLabel("Datos:"))
        self.cb_series = QComboBox()
        for k, (name, _) in SERIES.items():
            self.cb_series.addItem(name, k)
        self.cb_series.setToolTip("La 3ª cobertura tiene más detalle. Si tu zona aún no está "
                                  "publicada en ella, el asistente pasa solo a la 2ª.")
        self.cb_series.currentIndexChanged.connect(
            lambda _: self.set_series(self.cb_series.currentData()))
        ser.addWidget(self.cb_series, 1)
        ll.addLayout(ser)
        row = QHBoxLayout()
        b_ext = QPushButton("Abrir en mi navegador")
        b_ext.setToolTip("Si la web no se ve aquí. Después mueve los .laz descargados a la "
                         "carpeta LiDAR (se abre también).")
        b_ext.clicked.connect(self._open_external)
        row.addWidget(b_ext)
        self.btn_done = QPushButton("Listo")
        self.btn_done.setStyleSheet("font-weight:bold;padding:4px 14px")
        self.btn_done.clicked.connect(self.accept)
        row.addWidget(self.btn_done)
        ll.addLayout(row)

        # ---------------- derecha: web siempre visible, con un aviso encima mientras carga
        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        self.banner = QWidget()
        self.banner.setStyleSheet("background:#fff8e1")
        bl = QHBoxLayout(self.banner)
        bl.setContentsMargins(8, 4, 8, 4)
        self.lbl_wait = QLabel()
        self.lbl_wait.setWordWrap(True)
        self.lbl_wait.setStyleSheet("font-size:13px;color:#5d4037")
        bl.addWidget(self.lbl_wait, 1)
        self.slow_box = QWidget()
        sb = QHBoxLayout(self.slow_box)
        sb.setContentsMargins(0, 0, 0, 0)
        b_retry = QPushButton("⟳ Reintentar")
        b_retry.clicked.connect(self.load_series)
        sb.addWidget(b_retry)
        b_ext2 = QPushButton("Abrir en mi navegador")
        b_ext2.clicked.connect(self._open_external)
        sb.addWidget(b_ext2)
        self.slow_box.hide()
        bl.addWidget(self.slow_box)
        rl.addWidget(self.banner)
        rl.addWidget(self.view, 1)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(4, 4, 4, 4)
        lay.addWidget(left)
        lay.addWidget(right, 1)

        self.view.loadFinished.connect(self._load_done)
        self._t0 = time.time()
        self._wait_timer = QTimer(self, interval=1000, timeout=self._tick_wait)
        self._poll = QTimer(self, interval=1000, timeout=self._poll_search)
        self._ready = QTimer(self, interval=1000, timeout=self._check_ready)
        self.refresh_sheets()
        self.load_series()
        nxt = self._next_missing()
        if nxt:
            self.pending = nxt

    # ---------------------------------------------------------------- hojas
    def refresh_sheets(self):
        tiles = laz_catalog.scan(self.folder, self.extra)
        if self.bbox is None:
            self.lbl_sum.setText(f"{len(tiles)} hojas en la carpeta. Selecciona una zona en el "
                                 "mapa para ver cuáles te faltan.")
            self.btn_next.setEnabled(False)
            return
        self._sheets = laz_catalog.sheet_status(self.bbox, tiles, self.epsg)
        dl = {d["key"]: d for d in self._active_downloads()}
        self.list.clear()
        for sh in self._sheets:
            k = sh["key"]
            if sh["have"]:
                txt, col = f"✔  {k}   descargada", "#2e7d32"
            elif k in dl:
                txt, col = f"⬇  {k}   descargando {dl[k]['pct']}", "#ef6c00"
            else:
                txt, col = f"○  {k}   falta", "#c62828"
            it = QListWidgetItem(txt + ("   ◀" if k == self.current else ""))
            it.setForeground(QColor(col))
            it.setData(Qt.ItemDataRole.UserRole, k)
            self.list.addItem(it)
        have = sum(s["have"] for s in self._sheets)
        n = len(self._sheets)
        if have == n:
            self.lbl_sum.setText(f"✔ Ya tienes las {n} hojas de la zona. Pulsa Listo.")
            self.lbl_sum.setStyleSheet("font-weight:bold;font-size:13px;color:#2e7d32")
            self.btn_done.setText("Listo ✔")
            self.btn_next.setEnabled(False)
        else:
            self.lbl_sum.setText(f"Tienes {have} de {n} hojas. Faltan {n - have}.")
            self.lbl_sum.setStyleSheet("font-weight:bold;font-size:13px;color:#c62828")
            self.btn_next.setEnabled(True)

    def _next_missing(self) -> str | None:
        after = False
        miss = [s["key"] for s in self._sheets if not s["have"]]
        for k in miss:   # la siguiente a la actual, en orden de la lista
            if after:
                return k
            after = k == self.current
        return miss[0] if miss else None

    def search_next(self):
        k = self._next_missing()
        if k:
            self.search(k)

    # ---------------------------------------------------------------- web
    def set_series(self, series: str):
        if series == self.series:
            return
        self.series = series
        i = self.cb_series.findData(series)
        if self.cb_series.currentIndex() != i:
            self.cb_series.blockSignals(True)
            self.cb_series.setCurrentIndex(i)
            self.cb_series.blockSignals(False)
        if self.current:
            self.pending = self.current
        self.load_series()

    def load_series(self):
        self.loaded = False
        self._poll.stop()
        self._t0 = time.time()
        self.slow_box.hide()
        self.banner.show()
        self._tick_wait()
        self._wait_timer.start()
        self._ready.start()
        self.view.load(QUrl(SERIES[self.series][1]))

    def _tick_wait(self):
        s = int(time.time() - self._t0)
        msg = (f"Cargando la web oficial del CNIG… {s} s. Es lenta: en cuanto aparezca su "
               "buscador, busco la hoja yo solo.")
        if s >= SLOW_S:
            msg = ("La web del CNIG está tardando demasiado: puede estar caída o ir muy lenta. "
                   "Reintenta o ábrela en tu navegador.")
            self.slow_box.show()
        self.lbl_wait.setText(msg)

    def _load_done(self, ok: bool):
        if not ok and not self.loaded:
            self.lbl_wait.setText("No se pudo abrir la web del CNIG. Comprueba la conexión a "
                                  "internet y reintenta.")
            self.slow_box.show()
            self._wait_timer.stop()
            return
        self._check_ready()

    def _check_ready(self):
        if self.loaded:
            self._ready.stop()
            return
        if "cobertura" not in self.view.url().toString():
            return   # otra página dentro del CNIG (licencia, detalle…)
        self.view.page().runJavaScript(_JS_READY, 0, self._ready_result)

    def _ready_result(self, ok):
        if not ok or self.loaded:
            return
        self.loaded = True
        self._ready.stop()
        self._wait_timer.stop()
        self.banner.hide()
        if self.pending:
            k, self.pending = self.pending, None
            QTimer.singleShot(800, lambda: self.search(k))

    def search(self, key: str | None):
        if not key:
            return
        self.current = key
        self.refresh_sheets()
        if not self.loaded:
            self.pending = key
            self.lbl_status.setText(f"Buscaré la hoja {key} en cuanto cargue la web.")
            return
        queries = laz_catalog.cnig_queries(key, self.huso, self.series)
        self._search = {"key": key, "queries": queries, "qi": 0, "t0": 0.0}
        self._run_query()

    def _run_query(self):
        s = self._search
        q = s["queries"][s["qi"]]
        s["t0"] = time.time()
        label = f"{q}" if self.series == "3C" else f"{q} (hoja de 2×2 km de la 2ª cobertura)"
        self.lbl_status.setText(f"Buscando {label} en la web…")
        self.view.page().runJavaScript(_js_search(q), 0, lambda r: None)
        self._poll.start()

    def _poll_search(self):
        if not self._search:
            self._poll.stop()
            return
        self.view.page().runJavaScript(_JS_ROWS, 0, self._got_rows)

    def _got_rows(self, res):
        s = self._search
        if not s:
            return
        try:
            names = json.loads(res) if res else []
        except (TypeError, ValueError):
            names = []
        i = laz_catalog.best_cnig_row(names, s["key"], self.huso, self.series)
        if i >= 0:
            self._poll.stop()
            self._search = None
            self.view.page().runJavaScript(_js_highlight(i), 0, lambda r: None)
            self.lbl_status.setText(f"Hoja {s['key']}: pulsa ⬇ en la fila amarilla "
                                    f"({names[i]}).")
            return
        if time.time() - s["t0"] < SEARCH_TIMEOUT_S:
            return   # la lista aún se está cargando
        self._poll.stop()
        if s["qi"] + 1 < len(s["queries"]):
            s["qi"] += 1
            self._run_query()
            return
        self._search = None
        if self.series == "3C":
            self.lbl_status.setText(f"La hoja {s['key']} no está en la 3ª cobertura: la busco "
                                    "en la 2ª (menos detalle, pero sirve).")
            self.set_series("2C")
        else:
            self.lbl_status.setText(f"No encuentro la hoja {s['key']} en el CNIG. Puede que no "
                                    "esté publicada todavía.")

    def _open_external(self):
        QDesktopServices.openUrl(QUrl(SERIES[self.series][1]))
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.folder)))

    # ---------------------------------------------------------------- descargas
    def _active_downloads(self) -> list[dict]:
        out = []
        for d in self._downloads:
            if d.isFinished():
                continue
            tot, got = d.totalBytes(), d.receivedBytes()
            name = d.downloadFileName().upper().replace("_", "-")
            for sh in self._sheets:
                k2 = laz_catalog.key_2c(sh["key"])
                if f"-{sh['key']}-" in name or f"-{k2}-" in name:
                    out.append({"key": sh["key"], "pct": f"{got / tot:.0%}" if tot > 0 else "…"})
        return out

    def _on_download(self, d: QWebEngineDownloadRequest):
        if d.page() is not None and d.page().profile() is not cnig_profile():
            return
        d.setDownloadDirectory(str(self.folder))
        d.accept()
        self._downloads.append(d)
        it = QListWidgetItem(f"⬇ {d.downloadFileName()} …")
        self.dl_list.insertItem(0, it)
        self.lbl_status.setText("Descargando… puedes ir pidiendo la siguiente hoja.")
        last = {"t": 0.0}

        def upd():
            tot, got = d.totalBytes(), d.receivedBytes()
            it.setText(f"⬇ {d.downloadFileName()}  "
                       + (f"{got / tot:.0%}" if tot > 0 else f"{got / 1e6:.0f} MB"))
            if time.time() - last["t"] > 2:
                last["t"] = time.time()
                self.refresh_sheets()

        def fin():
            if d.state() == QWebEngineDownloadRequest.DownloadState.DownloadCompleted:
                it.setText(f"✔ {d.downloadFileName()}  ({d.receivedBytes() / 1e6:.0f} MB)")
                self.refresh_sheets()
                self.tilesChanged.emit()
                if self._next_missing() and not self._active_downloads():
                    self.lbl_status.setText("Hoja guardada. Paso a la siguiente que falta.")
                    QTimer.singleShot(1500, self.search_next)
            else:
                it.setText(f"✖ {d.downloadFileName()}  ({d.interruptReasonString() or 'cancelada'})")
                self.refresh_sheets()

        d.receivedBytesChanged.connect(upd)
        d.isFinishedChanged.connect(fin)

    def done(self, r):  # noqa: D401 - desconecta al cerrar
        self._poll.stop()
        self._wait_timer.stop()
        self._ready.stop()
        try:
            cnig_profile().downloadRequested.disconnect(self._on_download)
        except (RuntimeError, TypeError):
            pass
        super().done(r)
