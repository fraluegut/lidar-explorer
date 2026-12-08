"""Ventana principal: visor de mapa + panel de análisis."""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QUrl, Signal, Slot
from PySide6.QtGui import QAction, QDesktopServices
from PySide6.QtWebChannel import QWebChannel
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineSettings
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDockWidget, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .. import config
from ..analysis.pipeline import AnalysisParams, Cancelled, Pipeline, load_project
from ..geo import BBox, utm_epsg
from ..sources import laz_catalog

WEB = Path(__file__).parent / "web"


def file_url(p: str | Path) -> str:
    return QUrl.fromLocalFile(str(Path(p).resolve())).toString()


# --------------------------------------------------------------------- bridge
class Bridge(QObject):
    bboxSelected = Signal(float, float, float, float)
    selAction = Signal()
    featureClicked = Signal(int)
    pageReady = Signal()
    message = Signal(str)
    imageExported = Signal(str, str)
    projectCleared = Signal()
    labReadySig = Signal(str)
    labStateSig = Signal(str)

    @Slot(str)
    def labReady(self, info):
        self.labReadySig.emit(info)

    @Slot(str)
    def labState(self, st):
        self.labStateSig.emit(st)

    @Slot()
    def onProjectCleared(self):
        self.projectCleared.emit()

    @Slot()
    def ready(self):
        self.pageReady.emit()

    @Slot(float, float, float, float)
    def onBBox(self, w, s, e, n):
        self.bboxSelected.emit(w, s, e, n)

    @Slot()
    def onSelAction(self):
        self.selAction.emit()

    @Slot(int)
    def onFeatureClicked(self, fid):
        self.featureClicked.emit(fid)

    @Slot(str)
    def log(self, msg):
        self.message.emit(msg)

    @Slot(str, str)
    def saveImage(self, name, data_url):
        self.imageExported.emit(name, data_url)


class Page(QWebEnginePage):
    def javaScriptConsoleMessage(self, level, message, line, source):  # noqa: N802
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            print(f"[js] {message} ({source}:{line})", file=sys.stderr)


class FileDropList(QListWidget):
    """Lista que acepta ficheros arrastrados desde el explorador."""

    def __init__(self, on_drop):
        super().__init__()
        self._on_drop = on_drop
        self.setAcceptDrops(True)

    def dragEnterEvent(self, e):  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dragMoveEvent(self, e):  # noqa: N802
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):  # noqa: N802
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.isLocalFile()]
        if paths:
            self._on_drop(paths)
            e.acceptProposedAction()


# --------------------------------------------------------------------- worker
class Worker(QThread):
    progress = Signal(str, float)
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, bbox: BBox, params: AnalysisParams, out_root: str):
        super().__init__()
        self.bbox, self.params, self.out_root = bbox, params, out_root
        self._cancel = False
        self.pipeline: Pipeline | None = None

    def cancel(self):
        self._cancel = True

    def run(self):
        try:
            self.pipeline = Pipeline(self.bbox, self.params, self.out_root,
                                     progress=lambda m, f: self.progress.emit(m, f),
                                     cancel=lambda: self._cancel)
            self.pipeline.run()
            self.done.emit(load_project(self.pipeline.out))
        except Cancelled:
            self.failed.emit("Análisis cancelado")
        except Exception as e:  # mostrar al usuario cualquier fallo de red/datos
            import traceback

            traceback.print_exc()
            self.failed.emit(f"{type(e).__name__}: {e}")


# --------------------------------------------------------------- main window
class MainWindow(QMainWindow):
    def __init__(self, open_dir: str | None = None):
        super().__init__()
        self._pending_project = open_dir
        self.setWindowTitle("LiDAR Explorer — prospección remota")
        self.resize(1500, 920)
        self.settings = QSettings("lidar-explorer", "lidar-explorer")
        self.bbox: BBox | None = None
        self.worker: Worker | None = None
        self.features: list[dict] = []

        # mapa
        self.view = QWebEngineView(self)
        self.view.setPage(Page(self.view))
        s = self.view.settings()
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)
        s.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, True)
        self.bridge = Bridge()
        self.channel = QWebChannel(self.view.page())
        self.channel.registerObject("bridge", self.bridge)
        self.view.page().setWebChannel(self.channel)
        self.bridge.pageReady.connect(self._on_page_ready)
        self.bridge.bboxSelected.connect(self._on_bbox)
        self.bridge.selAction.connect(self._sel_action)
        self.bridge.featureClicked.connect(self._select_feature_row)
        self.bridge.message.connect(self.log)
        self.bridge.imageExported.connect(self._save_lab_image)
        self.bridge.projectCleared.connect(self._on_project_cleared)
        self.bridge.labReadySig.connect(self._on_lab_ready)
        self.bridge.labStateSig.connect(self._on_lab_state)
        self.view.load(QUrl.fromLocalFile(str(WEB / "map.html")))
        self.setCentralWidget(self.view)

        self._build_dock()
        self._build_menu()
        self.statusBar().showMessage("Selecciona una zona con «▭ Seleccionar zona»")

    # ------------------------------------------------------------- UI build
    def _build_menu(self):
        m = self.menuBar().addMenu("&Archivo")
        a = QAction("Abrir resultado anterior…", self, triggered=self.open_project)
        m.addAction(a)
        m.addAction(QAction("Cargar ráster local en el visor…", self, triggered=self.load_local_raster))
        m.addAction(QAction("Añadir capa WMS personalizada…", self, triggered=self.add_custom_wms))
        m.addSeparator()
        m.addAction(QAction("Salir", self, triggered=self.close))
        h = self.menuBar().addMenu("A&yuda")
        h.addAction(QAction("Descargar LiDAR PNOA (CNIG)…", self, triggered=lambda: QDesktopServices.openUrl(
            QUrl("https://centrodedescargas.cnig.es/CentroDescargas/lidar"))))
        h.addAction(QAction("Fototeca digital IGN…", self, triggered=lambda: QDesktopServices.openUrl(
            QUrl("https://fototeca.cnig.es/fototeca/"))))

    def _build_dock(self):
        dock = QDockWidget("Análisis", self)
        dock.setFeatures(QDockWidget.DockWidgetFeature.DockWidgetMovable
                         | QDockWidget.DockWidgetFeature.DockWidgetFloatable)
        tabs = QTabWidget()
        tabs.addTab(self._analysis_tab(), "Análisis")
        tabs.addTab(self._candidates_tab(), "Candidatos")
        from .relief_panel import ReliefPanel
        self.relief = ReliefPanel(self.js)
        self.relief_tab = tabs.addTab(self.relief, "Relieve")
        tabs.setTabEnabled(self.relief_tab, False)
        self.tabs = tabs
        dock.setWidget(tabs)
        dock.setMinimumWidth(380)
        self.addDockWidget(Qt.DockWidgetArea.LeftDockWidgetArea, dock)

    def _analysis_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)

        zone = QGroupBox("Zona")
        zf = QFormLayout(zone)
        self.lbl_bbox = QLabel("— sin seleccionar —")
        self.lbl_bbox.setWordWrap(True)
        self.ed_name = QLineEdit(placeholderText="nombre del análisis (opcional)")
        btn_sel = QPushButton("▭ Seleccionar en el mapa")
        btn_sel.clicked.connect(lambda: self.js("setSelectionMode(true)"))
        btn_coords = QPushButton("Introducir coordenadas…")
        btn_coords.clicked.connect(self._enter_bbox)
        row = QHBoxLayout()
        row.addWidget(btn_sel)
        row.addWidget(btn_coords)
        zf.addRow(row)
        zf.addRow("BBox:", self.lbl_bbox)
        zf.addRow("Nombre:", self.ed_name)
        lay.addWidget(zone)

        dem = QGroupBox("Modelo del terreno (LiDAR)")
        df = QFormLayout(dem)
        self.cb_dem = QComboBox()
        for k, v in config.DEM_SOURCES.items():
            self.cb_dem.addItem(v, k)
        last = self.settings.value("dem_source", "")
        if last in config.DEM_SOURCES:
            self.cb_dem.setCurrentIndex(list(config.DEM_SOURCES).index(last))
        self.cb_dem.currentIndexChanged.connect(self._dem_source_changed)
        self.files_list = FileDropList(self._files_dropped)
        self.files_list.setMaximumHeight(60)
        self.files_list.setToolTip("Arrastra aquí ficheros LAZ/LAS o GeoTIFF")
        self.btn_files = QPushButton("Elegir ficheros…")
        self.btn_files.clicked.connect(self._choose_files)
        self.sp_res = QDoubleSpinBox(decimals=2, minimum=0, maximum=100, singleStep=0.5, value=0)
        self.sp_res.setSpecialValueText("auto")
        self.sp_res.setSuffix(" m")
        # LiDAR: carpeta de hojas + asistente de descarga + cobertura de la zona
        self.laz_box = QWidget()
        ll = QVBoxLayout(self.laz_box)
        ll.setContentsMargins(0, 0, 0, 0)
        self.lbl_lazdir = QLabel()
        self.lbl_lazdir.setWordWrap(True)
        b_dir = QPushButton("Cambiar carpeta…")
        b_dir.clicked.connect(self._choose_laz_dir)
        b_open = QPushButton("Abrir")
        b_open.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.laz_dir()))))
        r1 = QHBoxLayout()
        r1.addWidget(self.lbl_lazdir, 1)
        r1.addWidget(b_dir)
        r1.addWidget(b_open)
        self.btn_dl = QPushButton("⬇ Descargar LiDAR de esta zona (CNIG)…")
        self.btn_dl.setStyleSheet("font-weight:bold;padding:5px")
        self.btn_dl.clicked.connect(self.open_lidar_download)
        self.lbl_cov = QLabel("Selecciona una zona para ver qué hojas LiDAR tienes.")
        self.lbl_cov.setWordWrap(True)
        ll.addLayout(r1)
        ll.addWidget(self.btn_dl)
        ll.addWidget(self.lbl_cov)
        self.coverage: laz_catalog.Coverage | None = None
        df.addRow("Fuente:", self.cb_dem)
        df.addRow(self.laz_box)
        df.addRow(self.btn_files)
        df.addRow(self.files_list)
        df.addRow("Resolución:", self.sp_res)
        lay.addWidget(dem)

        ess = QGroupBox("Detección")
        ef = QFormLayout(ess)
        self.sp_sigma = QDoubleSpinBox(minimum=0.5, maximum=6, value=2.5, singleStep=0.25, suffix=" σ")
        self.sp_sigma.setToolTip("Mayor = más exigente (menos candidatos, más fiables)")
        self.sp_maxc = QSpinBox(minimum=10, maximum=5000, value=150, singleStep=25)
        self.sp_maxc.setToolTip("Solo se muestran los mejores; el resto queda en descartados.geojson")
        self.ck_drain = QCheckBox("Ignorar ríos, arroyos y vaguadas", checked=True)
        self.ck_drain.setToolTip("Los cauces parecen zanjas y sus orillas muros: se excluyen "
                                 "(capa «Cauces y vaguadas» para ver qué se ha quitado)")
        ef.addRow("Exigencia:", self.sp_sigma)
        ef.addRow("Máx. candidatos:", self.sp_maxc)
        ef.addRow(self.ck_drain)
        self.ck_infra = QCheckBox("Ignorar carreteras, vías y edificios (OpenStreetMap)", checked=True)
        self.ck_infra.setToolTip("Sus terraplenes y cunetas parecen muros y zanjas. Descarga de "
                                 "OpenStreetMap solo el rectángulo de la zona")
        ef.addRow(self.ck_infra)
        self.sp_recent = QSpinBox(minimum=1999, maximum=2026, value=2005)
        self.sp_recent.setSpecialValueText("no ignorar")
        self.sp_recent.setToolTip(
            "Compara la ortofoto de ese año con la actual y excluye lo que cambió después "
            "(naves, balsas, desmontes, pistas nuevas). Las fotos antiguas se comparan con "
            "la de ese año, no con la actual. El mínimo (1999) desactiva el corte.")
        ef.addRow("Ignorar obras posteriores a:", self.sp_recent)
        self.ck_paths = QCheckBox("Caminos: actuales, antiguos y perdidos", checked=True)
        self.ck_paths.setToolTip("Busca caminos hundidos o elevados en el relieve y los colorea: "
                                 "amarillo si siguen en uso (OSM), naranja si se ven en fotos "
                                 "antiguas, morado si solo los ve el LiDAR")
        ef.addRow(self.ck_paths)
        self.ck_trees = QCheckBox("Árboles: viejos, desaparecidos, plantaciones y filas", checked=True)
        self.ck_trees.setToolTip(
            "Copas de árbol en el LiDAR y en las fotos antiguas. Las filas de árboles viejos "
            "suelen marcar lindes y caminos antiguos; las copas de 1956 dejan de contar como "
            "marcas; bajo arbolado el relieve es menos fiable y puntúa menos")
        ef.addRow(self.ck_trees)
        lay.addWidget(ess)

        self.btn_adv = QPushButton("▸ Opciones avanzadas")
        self.btn_adv.setFlat(True)
        self.btn_adv.setStyleSheet("text-align:left;color:#555")
        lay.addWidget(self.btn_adv)
        self.adv = QWidget()
        al = QVBoxLayout(self.adv)
        al.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.adv)
        self.adv.setVisible(False)

        def _toggle_adv():
            v = not self.adv.isVisible()
            self.adv.setVisible(v)
            self.btn_adv.setText(("▾" if v else "▸") + " Opciones avanzadas")
        self.btn_adv.clicked.connect(_toggle_adv)

        par = QGroupBox("Parámetros de detección")
        pf = QFormLayout(par)
        self.sp_lrm = QDoubleSpinBox(minimum=2, maximum=200, value=15, suffix=" m")
        self.sp_lrm.setToolTip("Radio del filtro del Modelo de Relieve Local: algo mayor que las estructuras buscadas")
        self.sp_svf = QDoubleSpinBox(minimum=2, maximum=200, value=20, suffix=" m")
        self.sp_dirs = QSpinBox(minimum=4, maximum=32, value=16)
        self.sp_amp = QDoubleSpinBox(minimum=0, maximum=5, value=0.15, singleStep=0.05, suffix=" m")
        self.sp_amp.setToolTip("Altura/profundidad mínima: por debajo es ruido del LiDAR")
        self.sp_minarea = QDoubleSpinBox(minimum=1, maximum=100000, value=20, suffix=" m²")
        self.sp_maxarea = QDoubleSpinBox(minimum=10, maximum=1e7, value=20000, suffix=" m²")
        self.ck_rings = QCheckBox("Buscar recintos circulares (Hough)", checked=True)
        pf.addRow("Radio LRM:", self.sp_lrm)
        pf.addRow("Radio SVF/apertura:", self.sp_svf)
        pf.addRow("Direcciones SVF:", self.sp_dirs)
        pf.addRow("Amplitud mín.:", self.sp_amp)
        pf.addRow("Área mín.:", self.sp_minarea)
        pf.addRow("Área máx.:", self.sp_maxarea)
        pf.addRow(self.ck_rings)
        al.addWidget(par)

        hist = QGroupBox("Fotografía aérea histórica (comparación con PNOA actual)")
        hl = QVBoxLayout(hist)
        self.hist_list = QListWidget()
        for o in config.OVERLAYS:
            if o["kind"] == "ortho" and o["id"] != config.REFERENCE_ORTHO:
                it = QListWidgetItem(o["name"])
                it.setData(Qt.ItemDataRole.UserRole, o["id"])
                it.setCheckState(Qt.CheckState.Checked if o["id"] in config.DEFAULT_HISTORIC
                                 else Qt.CheckState.Unchecked)
                self.hist_list.addItem(it)
        self.hist_list.setMaximumHeight(130)
        hl.addWidget(self.hist_list)
        hf = QFormLayout()
        self.sp_ortho = QDoubleSpinBox(minimum=0.25, maximum=10, value=1.0, singleStep=0.25, suffix=" m")
        self.sp_change = QDoubleSpinBox(minimum=0.1, maximum=1, value=0.5, singleStep=0.05)
        self.sp_change.setToolTip("Umbral de cambio (0.5 ≈ 3σ sobre el cambio típico de la zona)")
        hf.addRow("Resolución ortos:", self.sp_ortho)
        hf.addRow("Umbral cambio:", self.sp_change)
        hl.addLayout(hf)
        al.addWidget(hist)

        out = QHBoxLayout()
        self.ed_out = QLineEdit(self.settings.value("out_dir", str(Path.home() / "LidarExplorer")))
        b = QPushButton("…")
        b.setMaximumWidth(30)
        b.clicked.connect(self._choose_out)
        out.addWidget(QLabel("Salida:"))
        out.addWidget(self.ed_out)
        out.addWidget(b)
        al.addLayout(out)

        run = QHBoxLayout()
        self.btn_run = QPushButton("▶ Analizar zona")
        self.btn_run.setStyleSheet("font-weight:bold;padding:6px")
        self.btn_run.clicked.connect(self.run_analysis)
        self.btn_cancel = QPushButton("Cancelar", enabled=False)
        self.btn_cancel.clicked.connect(lambda: self.worker and self.worker.cancel())
        run.addWidget(self.btn_run)
        run.addWidget(self.btn_cancel)
        lay.addLayout(run)
        self.progress = QProgressBar(maximum=1000)
        lay.addWidget(self.progress)
        self.logbox = QPlainTextEdit(readOnly=True)
        self.logbox.setMaximumBlockCount(2000)
        self.logbox.setMaximumHeight(140)
        lay.addWidget(self.logbox)
        lay.addStretch(1)
        self._dem_source_changed()
        return w

    def _candidates_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        top = QHBoxLayout()
        self.ed_filter = QLineEdit(placeholderText="filtrar (tipo, origen, apoyos…)")
        self.ed_filter.textChanged.connect(self._fill_table)
        self.sp_minscore = QDoubleSpinBox(minimum=0, maximum=5, value=0, singleStep=0.05, prefix="score ≥ ")
        self.sp_minscore.valueChanged.connect(self._fill_table)
        top.addWidget(self.ed_filter)
        top.addWidget(self.sp_minscore)
        lay.addLayout(top)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Tipo", "Score", "Antes de 1960", "Área m²", "Apoyos"])
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.itemSelectionChanged.connect(self._row_selected)
        lay.addWidget(self.table)
        bot = QHBoxLayout()
        self.btn_folder = QPushButton("Abrir carpeta", enabled=False)
        self.btn_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.project_dir)))
        self.btn_report = QPushButton("Abrir informe", enabled=False)
        self.btn_report.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(Path(self.project_dir) / "informe.html"))))
        bot.addWidget(self.btn_folder)
        bot.addWidget(self.btn_report)
        lay.addLayout(bot)
        lay.addWidget(QLabel("<small>Los candidatos son anomalías automáticas: requieren "
                             "interpretación y verificación en campo.</small>"))
        return w

    # ------------------------------------------------------------- helpers
    def js(self, code: str):
        self.view.page().runJavaScript(code)

    def log(self, msg: str):
        self.logbox.appendPlainText(msg)

    def _on_page_ready(self):
        cat = {"basemaps": config.BASEMAPS, "overlays": config.OVERLAYS + self._custom_layers()}
        self.js(f"initCatalog({json.dumps(cat)})")
        if self._pending_project:
            d, self._pending_project = self._pending_project, None
            try:
                man = load_project(d)
            except FileNotFoundError:
                self.log(f"{d}: no contiene proyecto.json")
                return
            bb = man.get("bbox")
            if bb:
                self._on_bbox(*bb)
                self.js(f"setBBox({bb[0]},{bb[1]},{bb[2]},{bb[3]},false)")
            self.show_project(man)
            self.tabs.setCurrentIndex(1)

    def _on_bbox(self, w, s, e, n):
        try:
            self.bbox = BBox(w, s, e, n)
        except ValueError as ex:
            self.log(str(ex))
            return
        area = self.bbox.area_km2()
        warn = "  ⚠ demasiado grande" if area > config.MAX_AREA_KM2 else ""
        self.lbl_bbox.setText(f"{w:.5f}, {s:.5f}, {e:.5f}, {n:.5f}\n{area:.2f} km²{warn}")
        self.statusBar().showMessage(f"Zona seleccionada: {area:.2f} km²")
        self._update_coverage()

    def _enter_bbox(self):
        txt, ok = QInputDialog.getText(self, "Zona", "oeste, sur, este, norte (grados WGS84):")
        if not ok:
            return
        try:
            w, s, e, n = (float(v) for v in txt.replace(";", ",").split(","))
        except ValueError:
            QMessageBox.warning(self, "Zona", "Formato: -2.45, 41.80, -2.43, 41.82")
            return
        self._on_bbox(w, s, e, n)
        self.js(f"setBBox({w},{s},{e},{n},false)")

    def _dem_source_changed(self):
        src = self.cb_dem.currentData()
        self.settings.setValue("dem_source", src)
        laz = src == "local_laz"
        self.laz_box.setVisible(laz)
        self.btn_files.setVisible(src == "local_tif" or laz)
        self.files_list.setVisible(src == "local_tif" or laz)
        self.btn_files.setText("Añadir ficheros sueltos…" if laz else "Elegir ficheros…")
        self.lbl_lazdir.setText(f"Carpeta LiDAR: {self.laz_dir()}")
        if laz:
            self._update_coverage()

    # ------------------------------------------------------------- LiDAR local
    def laz_dir(self) -> Path:
        return Path(self.settings.value("laz_dir", str(laz_catalog.default_folder())))

    def _choose_laz_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta con hojas LiDAR (LAZ/LAS)", str(self.laz_dir()))
        if d:
            self.settings.setValue("laz_dir", d)
            self.lbl_lazdir.setText(f"Carpeta LiDAR: {d}")
            self._update_coverage()

    def _extra_files(self) -> list[str]:
        return [self.files_list.item(i).text() for i in range(self.files_list.count())]

    def _push_sel(self, sheets: list[dict] | None = None):
        """Estado de la zona para el mapa: hojas verdes/rojas y botón Analizar/Descargar."""
        if self.bbox is None:
            return
        area = self.bbox.area_km2()
        st = {"area": round(area, 2), "too_big": area > config.MAX_AREA_KM2,
              "max": config.MAX_AREA_KM2}
        if sheets is None:
            st.update(mode="online", sheets=[],
                      text=f"{area:.2f} km² · {config.DEM_SOURCES[self.cb_dem.currentData()]}")
        else:
            miss = sum(1 for x in sheets if not x["have"])
            st.update(mode="laz", sheets=sheets, missing=miss,
                      text=f"{len(sheets) - miss}/{len(sheets)} hojas LiDAR · {area:.2f} km²")
        self.js(f"setSelStatus({json.dumps(st)})")

    def _sel_action(self):
        if self.cb_dem.currentData() == "local_laz":
            self._update_coverage()
            if self.coverage is None or self.coverage.fraction < 0.98:
                self.open_lidar_download()
                return
        self.tabs.setCurrentIndex(0)
        self.run_analysis()

    def _update_coverage(self):
        if self.cb_dem.currentData() != "local_laz":
            self._push_sel(None)
            return
        try:
            tiles = laz_catalog.scan(self.laz_dir(), self._extra_files())
        except OSError as e:
            self.lbl_cov.setText(f"⚠ No se puede leer la carpeta: {e}")
            return
        if self.bbox is None:
            self.coverage = None
            self.lbl_cov.setText(f"{len(tiles)} hojas LiDAR en la carpeta. Selecciona una zona.")
            return
        epsg = utm_epsg(*self.bbox.center)
        cov = laz_catalog.coverage(self.bbox, tiles, epsg)
        self.coverage = cov
        self._push_sel(laz_catalog.sheet_status(self.bbox, tiles, epsg))
        txt = cov.summary()
        if cov.tiles:
            mpx = self.bbox.area_km2() * 1e6 / cov.suggested_res ** 2 / 1e6
            if mpx > 16:
                txt += (f"\n⚠ {mpx:.0f} Mpx a {cov.suggested_res:g} m: tardará. "
                        "Para el máximo detalle conviene una zona de 1–3 km².")
        color = "#2e7d32" if cov.fraction >= 0.98 else "#ef6c00" if cov.tiles else "#c62828"
        self.lbl_cov.setStyleSheet(f"color:{color}")
        self.lbl_cov.setText(txt)

    def open_lidar_download(self):
        from .lidar_download import LidarDownloadDialog
        dlg = LidarDownloadDialog(self.bbox, self.laz_dir(), self, extra=self._extra_files())
        dlg.tilesChanged.connect(self._update_coverage)
        dlg.exec()
        self._update_coverage()

    def _files_dropped(self, paths: list[str]):
        src = self.cb_dem.currentData()
        lidar = [p for p in paths if Path(p).suffix.lower() in (".laz", ".las")]
        tifs = [p for p in paths if Path(p).suffix.lower() in (".tif", ".tiff")]
        if lidar and src != "local_laz":
            self.cb_dem.setCurrentIndex(list(config.DEM_SOURCES).index("local_laz"))
        elif tifs and not lidar and src != "local_tif":
            self.cb_dem.setCurrentIndex(list(config.DEM_SOURCES).index("local_tif"))
        have = set(self._extra_files())
        for p in lidar or tifs:
            if p not in have:
                self.files_list.addItem(p)
        self._update_coverage()

    def _choose_files(self):
        src = self.cb_dem.currentData()
        filt = "LiDAR (*.laz *.las)" if src == "local_laz" else "GeoTIFF (*.tif *.tiff)"
        files, _ = QFileDialog.getOpenFileNames(self, "Ficheros", self.settings.value("data_dir", ""), filt)
        if files:
            self.settings.setValue("data_dir", str(Path(files[0]).parent))
            if src != "local_laz":
                self.files_list.clear()
            self.files_list.addItems([f for f in files if f not in self._extra_files()])
            self._update_coverage()

    def _choose_out(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de resultados", self.ed_out.text())
        if d:
            self.ed_out.setText(d)

    def _params(self) -> AnalysisParams:
        hist = [self.hist_list.item(i).data(Qt.ItemDataRole.UserRole)
                for i in range(self.hist_list.count())
                if self.hist_list.item(i).checkState() == Qt.CheckState.Checked]
        src = self.cb_dem.currentData()
        files = self._extra_files()
        res = self.sp_res.value()
        if src == "local_laz":
            self._update_coverage()
            if self.coverage and self.coverage.tiles:
                files = self.coverage.files
                if res <= 0:
                    res = self.coverage.suggested_res
        return AnalysisParams(
            dem_source=src,
            dem_files=files,
            dem_res=res, lrm_radius_m=self.sp_lrm.value(),
            svf_radius_m=self.sp_svf.value(), svf_dirs=self.sp_dirs.value(),
            sensitivity_sigma=self.sp_sigma.value(), min_area_m2=self.sp_minarea.value(),
            min_amplitude_m=self.sp_amp.value(), exclude_drainage=self.ck_drain.isChecked(),
            max_candidates=self.sp_maxc.value(), exclude_infrastructure=self.ck_infra.isChecked(),
            recent_after=(0 if self.sp_recent.value() == self.sp_recent.minimum()
                          else self.sp_recent.value()),
            detect_paths=self.ck_paths.isChecked(), detect_trees=self.ck_trees.isChecked(),
            max_area_m2=self.sp_maxarea.value(), detect_rings=self.ck_rings.isChecked(),
            historic_layers=hist, ortho_res=self.sp_ortho.value(),
            change_threshold=self.sp_change.value(), name=self.ed_name.text().strip(),
        )

    # ------------------------------------------------------------- analysis
    def run_analysis(self):
        if self.bbox is None:
            QMessageBox.information(self, "Zona", "Primero selecciona una zona en el mapa.")
            return
        p = self._params()
        if p.dem_source == "local_laz" and not p.dem_files:
            r = QMessageBox.question(
                self, "LiDAR", "No tienes hojas LiDAR que cubran esta zona.\n\n"
                "¿Abrir el asistente para descargarlas del CNIG?")
            if r == QMessageBox.StandardButton.Yes:
                self.open_lidar_download()
            return
        if p.dem_source == "local_laz" and self.coverage and self.coverage.fraction < 0.95:
            r = QMessageBox.question(
                self, "LiDAR", f"Las hojas solo cubren el {self.coverage.fraction:.0%} de la zona; "
                "el resto se rellenará por interpolación.\n\n¿Analizar igualmente?")
            if r != QMessageBox.StandardButton.Yes:
                return
        if p.dem_source == "local_tif" and not p.dem_files:
            QMessageBox.information(self, "MDT", "Elige o arrastra los GeoTIFF del MDT.")
            return
        if self.bbox.area_km2() > config.MAX_AREA_KM2:
            QMessageBox.warning(self, "Zona", f"Máximo {config.MAX_AREA_KM2} km² por análisis.")
            return
        self.settings.setValue("out_dir", self.ed_out.text())
        self.logbox.clear()
        self.btn_run.setEnabled(False)
        self.btn_cancel.setEnabled(True)
        self.worker = Worker(self.bbox, p, self.ed_out.text())
        self.worker.progress.connect(self._on_progress)
        self.worker.done.connect(self._on_done)
        self.worker.failed.connect(self._on_failed)
        self.worker.start()

    def _on_progress(self, msg: str, frac: float):
        self.log(msg)
        self.progress.setValue(int(frac * 1000))
        self.statusBar().showMessage(msg)

    def _finish(self):
        self.btn_run.setEnabled(True)
        self.btn_cancel.setEnabled(False)

    def _on_failed(self, msg: str):
        self._finish()
        self.log("✖ " + msg)
        QMessageBox.warning(self, "Análisis", msg)

    def _on_done(self, man: dict):
        self._finish()
        self.show_project(man)
        self.tabs.setCurrentIndex(1)

    def show_project(self, man: dict):
        self.project_dir = man["folder"]
        key = "r" + uuid.uuid4().hex[:6]
        web = dict(man)
        web["key"] = key
        web["overlays"] = [dict(o, url=file_url(o["file"])) for o in man["overlays"]]
        web.pop("log", None)
        lab = man.get("lab")
        if lab:
            base = Path(man["folder"]) / "web" / "lab"
            lab = dict(lab, name=man.get("nombre") or "zona",
                       base=file_url(base) + "/")
        web["lab"] = lab
        web.pop("params", None)
        self.js(f"addProject({json.dumps(web)})")
        self.features = man["features"]
        self._fill_table()
        self.btn_folder.setEnabled(True)
        self.btn_report.setEnabled(True)
        self.log(f"Resultados: {self.project_dir}")

    def _on_lab_ready(self, info: str):
        if info:
            self.relief.build(json.loads(info))
            self.tabs.setTabEnabled(self.relief_tab, True)
        else:
            self.relief._empty()
            self.tabs.setTabEnabled(self.relief_tab, False)

    def _on_lab_state(self, st: str):
        try:
            self.relief.update_state(json.loads(st))
        except (ValueError, KeyError) as e:
            self.log(f"⚠ Relieve: {e}")

    def _on_project_cleared(self):
        self.features = []
        self._fill_table()
        self.btn_folder.setEnabled(False)
        self.btn_report.setEnabled(False)
        self.statusBar().showMessage("Resultado quitado del visor (sigue en su carpeta)", 5000)

    def _fill_table(self):
        flt = self.ed_filter.text().lower()
        mins = self.sp_minscore.value()
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        for f in self.features:
            p = f["properties"]
            txt = " ".join(str(v) for v in p.values()).lower()
            if flt and flt not in txt:
                continue
            if p.get("score_total", 0) < mins:
                continue
            r = self.table.rowCount()
            self.table.insertRow(r)
            vals = [p.get("id"), p.get("tipo"), p.get("score_total"), p.get("antes_1960", ""),
                    p.get("area_m2"), p.get("apoyos", "")]
            for c, v in enumerate(vals):
                it = QTableWidgetItem()
                it.setData(Qt.ItemDataRole.DisplayRole, v if isinstance(v, (int, float)) else str(v))
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        self.table.sortItems(2, Qt.SortOrder.DescendingOrder)

    def _row_selected(self):
        rows = self.table.selectionModel().selectedRows()
        if rows:
            fid = self.table.item(rows[0].row(), 0).data(Qt.ItemDataRole.DisplayRole)
            self.js(f"flyToFeature({int(fid)})")

    def _select_feature_row(self, fid: int):
        for r in range(self.table.rowCount()):
            if self.table.item(r, 0).data(Qt.ItemDataRole.DisplayRole) == fid:
                self.table.blockSignals(True)
                self.table.selectRow(r)
                self.table.blockSignals(False)
                self.table.scrollToItem(self.table.item(r, 0))
                break

    # ------------------------------------------------------------- extras
    def _save_lab_image(self, name: str, data_url: str):
        import base64
        from ..analysis.lab import save_export
        if not getattr(self, "project_dir", None):
            return
        try:
            png = base64.b64decode(data_url.split(",", 1)[1])
            p = save_export(self.project_dir, name, png)
        except Exception as e:
            self.log(f"⚠ Exportar imagen: {e}")
            return
        self.log(f"Imagen georreferenciada guardada: {p}")
        self.statusBar().showMessage(f"Guardado {p.name} (+ .pgw/.prj, EPSG:3857)", 8000)

    def open_project(self):
        d = QFileDialog.getExistingDirectory(self, "Carpeta de resultado", self.ed_out.text())
        if not d:
            return
        try:
            self.show_project(load_project(d))
        except FileNotFoundError:
            QMessageBox.warning(self, "Abrir", "La carpeta no contiene proyecto.json")

    def load_local_raster(self):
        f, _ = QFileDialog.getOpenFileName(self, "Ráster", self.settings.value("data_dir", ""),
                                           "GeoTIFF (*.tif *.tiff)")
        if not f:
            return
        import tempfile

        from ..geo import Raster
        from ..render import colorize, write_web_overlay

        r = Raster.load(f)
        if r.data.ndim == 3 and r.data.shape[0] >= 3:
            import numpy as np

            rgb = r.data[:3].transpose(1, 2, 0).astype("float32")
            lo, hi = np.percentile(rgb, [1, 99])
            rgb = ((rgb - lo) / max(hi - lo, 1e-6)).clip(0, 1) * 255
            rgba = np.dstack([rgb.astype("uint8"), np.full(rgb.shape[:2], 255, "uint8")])
        else:
            a = r.data if r.data.ndim == 2 else r.data[0]
            a = a.astype("float32")
            if r.nodata is not None:
                a[a == r.nodata] = float("nan")
            rgba = colorize(a, "gray")
        png = Path(tempfile.gettempdir()) / f"lidarexp_{uuid.uuid4().hex[:8]}.png"
        bounds = write_web_overlay(rgba, r.grid, png)
        o = {"id": "loc_" + uuid.uuid4().hex[:6], "name": Path(f).name, "url": file_url(png), "bounds": bounds}
        self.js(f"addLocalRaster({json.dumps(o)})")

    def _custom_layers(self) -> list[dict]:
        try:
            return json.loads(self.settings.value("custom_layers", "[]"))
        except Exception:
            return []

    def add_custom_wms(self):
        url, ok = QInputDialog.getText(self, "WMS", "URL del servicio WMS:")
        if not ok or not url.strip():
            return
        layer, ok = QInputDialog.getText(self, "WMS", "Nombre de la capa (LAYERS):")
        if not ok or not layer.strip():
            return
        name, ok = QInputDialog.getText(self, "WMS", "Título a mostrar:", text=layer)
        o = {"id": "cw_" + uuid.uuid4().hex[:6], "name": name or layer, "kind": "custom",
             "group": "Capas personalizadas", "type": "wms", "url": url.strip(),
             "layer": layer.strip(), "format": "image/png", "transparent": True, "custom": True}
        layers = self._custom_layers() + [o]
        self.settings.setValue("custom_layers", json.dumps(layers))
        self.js(f"addCustomLayer({json.dumps(o)})")

    def closeEvent(self, ev):  # noqa: N802
        if self.worker and self.worker.isRunning():
            self.worker.cancel()
            self.worker.wait(5000)
        ev.accept()


def _is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def _prepare_env():
    """Entorno de QtWebEngine. En WSL2/WSLg la GPU virtual hace abortar al visor:
    se fuerza X11, OpenGL por software y WebGL con SwiftShader (lo mismo que
    scripts/lanzar_wsl.sh), salvo que el usuario ya haya fijado esas variables."""
    flags = os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS", "")
    if _is_wsl():
        os.environ.setdefault("QTWEBENGINE_FORCE_USE_GBM", "0")
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb")
        os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
        for f in ("--use-angle=swiftshader", "--enable-unsafe-swiftshader"):
            if f not in flags:
                flags += " " + f
    elif "--ignore-gpu-blocklist" not in flags:
        flags += " --ignore-gpu-blocklist"
    os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] = flags.strip()
    if hasattr(os, "geteuid") and os.geteuid() == 0 and "--no-sandbox" not in flags:
        # Chromium se niega a arrancar como root con su sandbox: no lo desactivamos por
        # nuestra cuenta, se avisa de cómo hacerlo si se acepta el riesgo
        print("Ejecutas como root: el visor (Chromium) no arranca como root con su sandbox.\n"
              "Mejor: lánzalo con un usuario normal. O, aceptando el riesgo, añade tú --no-sandbox:\n"
              "  QTWEBENGINE_CHROMIUM_FLAGS=--no-sandbox uv run lidar-explorer", file=sys.stderr)
        sys.exit(1)


def main():
    _prepare_env()
    from PySide6.QtWidgets import QApplication

    app = QApplication(sys.argv)
    app.setApplicationName("LiDAR Explorer")
    # python run.py [carpeta_de_resultado]  → abre ese resultado al arrancar
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    w = MainWindow(args[0] if args else None)
    w.show()
    sys.exit(app.exec())
