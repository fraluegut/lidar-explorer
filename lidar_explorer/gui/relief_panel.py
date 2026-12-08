"""Pestaña «Relieve»: controles nativos del estudio de relieve en vivo.

El render sigue en el visor (WebGL, lab.js); esta pestaña solo envía órdenes a
``window.labApi`` y refleja el estado que el visor le devuelve (también cuando se
cambia con el teclado sobre el mapa). Así el mapa queda libre de paneles.
"""
from __future__ import annotations

import json
import math
from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QGroupBox, QHBoxLayout, QLabel, QPushButton, QScrollArea,
    QSlider, QToolButton, QVBoxLayout, QWidget,
)

SHORTCUTS = ("Con el ratón sobre el mapa: 1–9 presets · Q/E girar luz · W/S altura del sol · "
             "Z/X exageración · mantener L: linterna · Espacio: capa sola · P exportar · ? ayuda")


def _z_to_pos(z: float) -> int:
    return round((math.log2(max(z, 0.5)) + 1) / 6 * 100)


def _pos_to_z(p: int) -> float:
    return 2 ** (p / 100 * 6 - 1)


def _g_to_pos(g: float) -> int:
    return round(math.log2(max(g, 1e-3)) * 50)


def _pos_to_g(p: int) -> float:
    return 2 ** (p / 50)


class ReliefPanel(QScrollArea):
    def __init__(self, run_js: Callable[[str], None]):
        super().__init__()
        self._js = run_js
        self.setWidgetResizable(True)
        self.info: dict | None = None
        self._sliders: dict[str, tuple[QSlider, QLabel, Callable, Callable]] = {}
        self._rows: dict[str, dict] = {}
        self._empty()

    # ------------------------------------------------------------------ util
    def call(self, fn: str, *args):
        self._js(f"window.labApi && labApi.{fn}({', '.join(json.dumps(a) for a in args)})")

    def _empty(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        lab = QLabel("Abre o genera un resultado para estudiar el relieve.")
        lab.setWordWrap(True)
        lay.addWidget(lab)
        lay.addStretch(1)
        self.setWidget(w)
        self.info = None
        self._sliders.clear()
        self._rows.clear()

    def _slider(self, grid: QGridLayout, row: int, key: str, label: str, lo: int, hi: int,
                to_pos: Callable[[float], int], from_pos: Callable[[int], float],
                fmt: Callable[[float], str], tip: str = ""):
        s = QSlider(Qt.Orientation.Horizontal, minimum=lo, maximum=hi)
        s.setToolTip(tip)
        val = QLabel()
        val.setMinimumWidth(44)
        val.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        def moved(p):
            v = from_pos(p)
            val.setText(fmt(v))
            self.call("set", key, v)
        s.valueChanged.connect(moved)
        grid.addWidget(QLabel(label), row, 0)
        grid.addWidget(s, row, 1)
        grid.addWidget(val, row, 2)
        self._sliders[key] = (s, val, to_pos, fmt)

    # ----------------------------------------------------------------- build
    def build(self, info: dict):
        self._sliders.clear()
        self._rows.clear()
        self.info = info
        w = QWidget()
        lay = QVBoxLayout(w)

        top = QHBoxLayout()
        self.lbl_mode = QLabel()
        self.lbl_mode.setWordWrap(True)
        self.btn_mix = QPushButton("Ver mezcla")
        self.btn_mix.setToolTip("Quita el «solo» y vuelve a la mezcla de capas (M)")
        self.btn_mix.clicked.connect(lambda: self.call("mix"))
        b_exp = QPushButton("💾 PNG")
        b_exp.setToolTip("Exportar la vista como PNG georreferenciado (P)")
        b_exp.clicked.connect(lambda: self.call("exportImage"))
        top.addWidget(self.lbl_mode, 1)
        top.addWidget(self.btn_mix)
        top.addWidget(b_exp)
        lay.addLayout(top)

        pre = QGroupBox("Vistas rápidas")
        pg = QGridLayout(pre)
        pg.setSpacing(3)
        for i, p in enumerate(info["presets"]):
            b = QPushButton(f"{p['key']}  {p['name']}")
            b.setToolTip(f"{p['desc']} (tecla {p['key']})")
            b.setStyleSheet("text-align:left;padding:3px 6px")
            b.clicked.connect(lambda _=False, k=p["key"]: self.call("preset", k))
            pg.addWidget(b, i // 2, i % 2)
        lay.addWidget(pre)

        light = QGroupBox("Luz y relieve")
        lg = QGridLayout(light)
        self._slider(lg, 0, "az", "Azimut luz", 0, 359, round, float, lambda v: f"{v:.0f}°",
                     "Dirección de la luz (Q/E)")
        self._slider(lg, 1, "alt", "Altura sol", 1, 90, round, float, lambda v: f"{v:.0f}°",
                     "Bajo = luz rasante, sombras largas (W/S)")
        self._slider(lg, 2, "z", "Exageración", 0, 100, _z_to_pos, _pos_to_z,
                     lambda v: f"×{v:.1f}" if v < 10 else f"×{v:.0f}", "Multiplica las alturas (Z/X)")
        self.ck_spin = QCheckBox("Girar la luz sola (R)")
        self.ck_spin.toggled.connect(lambda v: self.call("spin", v))
        lg.addWidget(self.ck_spin, 3, 0, 1, 3)
        lay.addWidget(light)

        layers = QGroupBox("Capas (de abajo arriba)")
        cg = QGridLayout(layers)
        cg.setHorizontalSpacing(4)
        cg.setVerticalSpacing(2)
        r = 0
        for l in info["layers"]:
            lid = l["id"]
            ck = QCheckBox(l["name"])
            ck.setToolTip(l["hint"])
            ck.toggled.connect(lambda v, i=lid: self.call("layer", i, "on", v))
            solo = QToolButton(text="S", checkable=True)
            solo.setToolTip("Ver esta capa sola (otra vez: mezcla). Ctrl+clic: añadirla al solo")
            solo.clicked.connect(lambda _=False, i=lid: self.call(
                "solo", i, bool(QApplicationModifiers.ctrl())))
            op = QSlider(Qt.Orientation.Horizontal, minimum=0, maximum=100)
            op.setMaximumWidth(80)
            op.setToolTip("Opacidad")
            op.valueChanged.connect(lambda v, i=lid: self.call("layer", i, "op", v / 100))
            bl = QComboBox()
            bl.addItems(info["blends"])
            bl.setToolTip("Modo de fusión con lo que hay debajo")
            bl.currentIndexChanged.connect(lambda v, i=lid: self.call("layer", i, "blend", v))
            cg.addWidget(ck, r, 0)
            cg.addWidget(solo, r, 1)
            cg.addWidget(op, r, 2)
            cg.addWidget(bl, r, 3)
            self._rows[lid] = {"ck": ck, "solo": solo, "op": op, "blend": bl}
            r += 1
            if lid == "photo":
                ph = QComboBox()
                for p in info["photos"]:
                    ph.addItem(p["name"], p["id"])
                ph.currentIndexChanged.connect(lambda _: self.call("set", "photo", ph.currentData()))
                ds = QComboBox()
                ds.addItems(info["ds_modes"])
                ds.setToolTip("Estiramiento por decorrelación: realza diferencias de color (D)")
                ds.currentIndexChanged.connect(lambda v: self.call("set", "ds", v))
                sub = QHBoxLayout()
                sub.setContentsMargins(18, 0, 0, 4)
                sub.addWidget(ph, 1)
                sub.addWidget(ds)
                cg.addLayout(sub, r, 0, 1, 4)
                self._rows[lid].update(photo=ph, ds=ds)
                r += 1
            if lid == "lrm":
                rad = QComboBox()
                for x in info["lrm_radii"]:
                    rad.addItem(f"radio {x:g} m", x)
                rad.setToolTip("Algo mayor que el tamaño de lo que buscas")
                rad.currentIndexChanged.connect(lambda _: self.call("set", "lrmR", rad.currentData()))
                sub = QHBoxLayout()
                sub.setContentsMargins(18, 0, 0, 4)
                sub.addWidget(rad)
                sub.addStretch(1)
                cg.addLayout(sub, r, 0, 1, 4)
                self._rows[lid]["radius"] = rad
                r += 1
        cg.setColumnStretch(0, 1)
        lay.addWidget(layers)

        glob = QGroupBox("Ajuste global")
        gg = QGridLayout(glob)
        self._slider(gg, 0, "bright", "Brillo", -50, 50, lambda v: round(v * 100),
                     lambda p: p / 100, lambda v: f"{v * 100:.0f}", "B/N")
        self._slider(gg, 1, "contrast", "Contraste", -50, 50, _g_to_pos, _pos_to_g,
                     lambda v: f"{v:.2f}", "[ / ]")
        self._slider(gg, 2, "gamma", "Gamma", -100, 100, _g_to_pos, _pos_to_g,
                     lambda v: f"{v:.2f}", "G/H: subir gamma aclara sombras")
        lay.addWidget(glob)

        hint = QLabel(f"<small>{SHORTCUTS}<br>{info.get('info', '')}</small>")
        hint.setWordWrap(True)
        hint.setStyleSheet("color:#666")
        lay.addWidget(hint)
        b_help = QPushButton("Todos los atajos…")
        b_help.clicked.connect(lambda: self.call("help"))
        lay.addWidget(b_help, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)
        self.setWidget(w)

    # ---------------------------------------------------------------- estado
    def update_state(self, st: dict):
        if not self.info:
            return
        for key, (s, val, to_pos, fmt) in self._sliders.items():
            if key not in st or s.isSliderDown():
                continue
            s.blockSignals(True)
            s.setValue(to_pos(st[key]))
            s.blockSignals(False)
            val.setText(fmt(st[key]))
        self.ck_spin.blockSignals(True)
        self.ck_spin.setChecked(bool(st.get("spin")))
        self.ck_spin.blockSignals(False)
        names = {l["id"]: l["name"] for l in self.info["layers"]}
        solos = st.get("solos") or []
        self.lbl_mode.setText("<b style='color:#b8860b'>Sola: " + " + ".join(names.get(i, i) for i in solos)
                              + "</b>" if solos else "Viendo la mezcla de capas activas")
        self.btn_mix.setEnabled(bool(solos))
        for lid, w in self._rows.items():
            ls = st["layers"].get(lid)
            if not ls:
                continue
            for k, setter in (("ck", lambda x: x.setChecked(bool(ls["on"]))),
                              ("solo", lambda x: x.setChecked(bool(ls["solo"]))),
                              ("op", lambda x: None if x.isSliderDown() else x.setValue(round(ls["op"] * 100))),
                              ("blend", lambda x: x.setCurrentIndex(int(ls["blend"])))):
                x = w[k]
                x.blockSignals(True)
                setter(x)
                x.blockSignals(False)
            for k, v in (("photo", st.get("photo")), ("radius", st.get("lrmR"))):
                if k in w and v is not None:
                    i = w[k].findData(v)
                    if i >= 0:
                        w[k].blockSignals(True)
                        w[k].setCurrentIndex(i)
                        w[k].blockSignals(False)
            if "ds" in w:
                w["ds"].blockSignals(True)
                w["ds"].setCurrentIndex(int(st.get("ds") or 0))
                w["ds"].blockSignals(False)


class QApplicationModifiers:
    @staticmethod
    def ctrl() -> bool:
        from PySide6.QtWidgets import QApplication
        return bool(QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
