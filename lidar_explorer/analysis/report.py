"""Informe HTML autónomo del análisis (abre en cualquier navegador)."""
from __future__ import annotations

import html
import json
from pathlib import Path


def write_report(folder: Path, manifest: dict, feats: list[dict]) -> Path:
    rows = []
    for f in feats[:300]:
        p = f["properties"]
        ring = f["geometry"]["coordinates"][0]
        lon = sum(c[0] for c in ring) / len(ring)
        lat = sum(c[1] for c in ring) / len(ring)
        rows.append(
            "<tr>" + "".join(f"<td>{html.escape(str(v))}</td>" for v in (
                p.get("id"), p.get("tipo"), p.get("origen"), p.get("area_m2"),
                p.get("amplitud_m", ""), p.get("score_total"), p.get("apoyos", ""),
            )) + f'<td><a href="https://www.openstreetmap.org/?mlat={lat:.6f}&mlon={lon:.6f}#map=18/{lat:.6f}/{lon:.6f}">'
            f"{lat:.5f}, {lon:.5f}</a></td></tr>"
        )
    thumbs = "".join(
        f'<figure><img src="web/{Path(o["file"]).name}"><figcaption>{html.escape(o["name"])}</figcaption></figure>'
        for o in manifest["overlays"]
    )
    params = html.escape(json.dumps(manifest["params"], ensure_ascii=False, indent=1))
    log = html.escape("\n".join(manifest["log"]))
    doc = f"""<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">
<title>Informe {html.escape(manifest['nombre'] or 'zona')}</title>
<style>
body{{font-family:system-ui,sans-serif;margin:2rem;max-width:1200px;color:#222}}
table{{border-collapse:collapse;width:100%;font-size:13px}}
td,th{{border-bottom:1px solid #ddd;padding:4px 6px;text-align:left}}
th{{background:#f3f3f3;position:sticky;top:0}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(220px,1fr));gap:12px}}
figure{{margin:0}} img{{width:100%;border:1px solid #ccc;background:#eee}}
figcaption{{font-size:12px;color:#555}} pre{{background:#f6f6f6;padding:8px;font-size:12px;overflow:auto}}
</style></head><body>
<h1>Informe de prospección remota</h1>
<p><b>Zona:</b> {manifest['bbox']} (lon/lat) · <b>Creado:</b> {manifest['creado']} ·
<b>Candidatos:</b> {len(feats)} · <b>Tiempo:</b> {manifest['segundos']} s</p>
<p><i>Los candidatos son anomalías detectadas automáticamente: requieren interpretación
experta y verificación en campo. Muchos serán de origen natural, agrícola o reciente.</i></p>
<h2>Capas generadas</h2><div class="grid">{thumbs}</div>
<h2>Candidatos (ordenados por puntuación)</h2>
<table><tr><th>#</th><th>Tipo</th><th>Origen</th><th>Área m²</th><th>Amplitud m</th>
<th>Score</th><th>Apoyos</th><th>Lat, Lon</th></tr>{''.join(rows)}</table>
<h2>Parámetros</h2><pre>{params}</pre>
<h2>Registro</h2><pre>{log}</pre>
</body></html>"""
    out = folder / "informe.html"
    out.write_text(doc, encoding="utf-8")
    return out
