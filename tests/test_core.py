import numpy as np
import pytest
from rasterio.crs import CRS
from rasterio.transform import from_origin

from lidar_explorer.analysis import change, detect, terrain
from pathlib import Path

from lidar_explorer.geo import BBox, Grid, utm_epsg
from lidar_explorer.sources.dem import parse_ascii_grid

RES = 1.0


@pytest.fixture
def grid():
    return Grid(CRS.from_epsg(25830), from_origin(500000, 4600400, RES, RES), 400, 400)


@pytest.fixture
def synthetic_dem():
    """Ladera suave con túmulo, foso anular y muro lineal."""
    yy, xx = np.mgrid[0:400, 0:400].astype(np.float32)
    dem = 100 + 0.02 * xx + 0.01 * yy
    rng = np.random.default_rng(0)
    dem += rng.normal(0, 0.02, dem.shape)
    # túmulo: r=6 m, h=1 m en (100, 100)
    d = np.hypot(xx - 100, yy - 100)
    dem += np.clip(1 - (d / 6) ** 2, 0, None)
    # foso anular: radio 30 m, ancho 3 m, prof 0.8 m en (280, 120)
    d2 = np.hypot(xx - 280, yy - 120)
    dem -= 0.8 * np.exp(-((d2 - 30) / 1.5) ** 2)
    # muro: 2 m ancho, 0.6 m alto, 120 m largo, horizontal en fila 320
    dem[319:321, 60:180] += 0.6
    return dem.astype(np.float32)


def test_utm_epsg():
    assert utm_epsg(-3.7, 40.4) == 25830
    assert utm_epsg(-8.5, 42.9) == 25829
    assert utm_epsg(2.1, 41.4) == 25831
    assert utm_epsg(-70, -33) == 32719


def test_grid_from_bbox():
    g = Grid.from_bbox(BBox(-3.71, 40.41, -3.70, 40.42), 5)
    assert g.crs.to_epsg() == 25830
    assert 150 < g.width < 200 and 200 < g.height < 240
    assert g.transform.c % 5 == 0


def test_hillshade_direction():
    yy, xx = np.mgrid[0:50, 0:50].astype(np.float32)
    rising_east = xx * 0.5   # ladera orientada al oeste
    rising_west = -xx * 0.5  # ladera orientada al este
    a = terrain.hillshade(rising_east, 1, azimuth=270, altitude=30).mean()
    b = terrain.hillshade(rising_west, 1, azimuth=270, altitude=30).mean()
    assert a > b  # luz desde el oeste ilumina la ladera que mira al oeste


def test_lrm_removes_trend(synthetic_dem):
    lrm = terrain.local_relief_model(synthetic_dem, RES, 15)
    assert lrm[100, 100] > 0.6        # túmulo
    assert lrm[120, 310] < -0.3       # foso (x=280+30)
    assert abs(np.median(lrm)) < 0.05


def test_horizon_products(synthetic_dem):
    hp = terrain.horizon_products(synthetic_dem, RES, 10, 8)
    svf = hp["svf"]
    assert svf.min() >= 0 and svf.max() <= 1.0001
    assert svf[120, 310] < np.median(svf)          # dentro del foso: cielo más cerrado
    assert hp["openness_pos"][100, 100] > np.median(hp["openness_pos"])  # cima del túmulo


def test_detect_relief_anomalies(synthetic_dem, grid):
    lrm = terrain.local_relief_model(synthetic_dem, RES, 15)
    feats = detect.relief_anomalies(lrm, grid, k_sigma=3, min_area_m2=10)
    kinds = [f["properties"]["tipo"] for f in feats]
    assert any(k.startswith("circular: túmulo") for k in kinds), kinds
    assert any(k.startswith("lineal: muro") for k in kinds), kinds
    for f in feats:
        ring = f["geometry"]["coordinates"][0]
        assert ring[0] == ring[-1]
        assert -4 < ring[0][0] < -2 and 41 < ring[0][1] < 42   # UTM30 → lon/lat plausible
        assert 0 <= f["properties"]["circularidad"] <= 1


def test_ring_detection(synthetic_dem, grid):
    lrm = terrain.local_relief_model(synthetic_dem, RES, 15)
    rings = detect.ring_structures(lrm, grid, radii_m=(20, 40), threshold=0.3)
    assert rings
    radii = [r["properties"]["radio_m"] for r in rings[:3]]
    assert any(25 <= r <= 35 for r in radii), radii


def test_vat_range(synthetic_dem):
    hs = terrain.hillshade(synthetic_dem, RES)
    slp = terrain.slope(synthetic_dem, RES)
    hp = terrain.horizon_products(synthetic_dem, RES, 8, 8)
    v = terrain.vat_composite(hs, slp, hp["svf"], hp["openness_pos"])
    assert v.min() >= 0 and v.max() <= 1


def test_quantization():
    a = np.round(np.random.default_rng(1).uniform(0, 100, (50, 50)))
    assert terrain.quantization(a) > 0.99
    assert terrain.quantization(a + 0.123) < 0.01


def test_parse_ascii_grid_multipart():
    txt = ("\r\n--wcs\r\nContent-Type: application/asc\r\n\r\n"
           "ncols 3\nnrows 2\nxllcorner 100\nyllcorner 200\ncellsize 5\nNODATA_value -9999\n"
           " 1.5 2.5 3.5\n 4.5 -9999 6.5\n--wcs--\n")
    arr, h = parse_ascii_grid(txt)
    assert arr.shape == (2, 3)
    assert arr[0, 0] == 1.5 and np.isnan(arr[1, 1])
    assert h["cellsize"] == 5


def test_change_detects_removed_structure():
    rng = np.random.default_rng(2)
    base = rng.normal(0.5, 0.05, (200, 200)).clip(0, 1)
    old = base.copy()
    old[80:120, 80:120] = 0.15  # edificio/estructura que desaparece
    new = base
    to_rgb = lambda g: np.repeat((g * 255).astype(np.uint8)[None], 3, 0)
    valid = np.ones(base.shape, bool)
    out = change.compare(to_rgb(old), to_rgb(new), valid, 1.0)
    ch = out["change"]
    assert ch[78:122, 78:122].mean() > 3 * ch[:50, :50].mean()


def test_laz_rasterization(tmp_path):
    laspy = pytest.importorskip("laspy")
    from lidar_explorer.sources.pointcloud import load_laz_dtm

    n = 40000
    rng = np.random.default_rng(3)
    x = rng.uniform(500000, 500050, n)
    y = rng.uniform(4600000, 4600050, n)
    z = 100 + 0.1 * (x - 500000)
    cls = np.full(n, 2, np.uint8)
    veg = rng.random(n) < 0.3
    z = np.where(veg, z + 5, z)
    cls[veg] = 5
    hdr = laspy.LasHeader(point_format=3, version="1.2")
    hdr.scales = [0.01, 0.01, 0.01]
    hdr.offsets = [500000, 4600000, 0]
    las = laspy.LasData(hdr)
    las.x, las.y, las.z, las.classification = x, y, z, cls
    p = tmp_path / "t.laz"
    las.write(p)
    g = Grid(CRS.from_epsg(25830), from_origin(500000, 4600050, 1, 1), 50, 50)
    r = load_laz_dtm([p], g)
    exp = 100 + 0.1 * (np.arange(50) + 0.5)
    assert np.allclose(r.data.mean(0), exp, atol=0.1)          # suelo sin vegetación
    assert (r.meta["dsm"] - r.data).mean() > 3                  # MDS capta la vegetación


def test_lab_stack_roundtrip(tmp_path, grid, synthetic_dem):
    """La pila del estudio de relieve conserva las alturas (cuantización 16 bits)."""
    import json

    from lidar_explorer.analysis.lab import build_lab, decode_png, save_export
    from lidar_explorer.geo import Raster

    (tmp_path / "raster").mkdir()
    Raster(synthetic_dem, grid).save(tmp_path / "raster" / "dem.tif")
    hp = terrain.horizon_products(synthetic_dem, RES, 10, 8)
    Raster(hp["svf"], grid).save(tmp_path / "raster" / "svf.tif")
    meta = build_lab(tmp_path, progress=lambda m: None)
    assert meta["layers"]["dem"]["lo"] < 101 and "svf" in meta["layers"]
    assert meta["lrm_radii"][0] == 5 and abs(meta["cell_m"] - RES) < 0.05
    st = meta["layers"]["dem"]
    d = decode_png(tmp_path / "web" / "lab" / "dem.png", st["lo"], st["hi"])
    v = d[np.isfinite(d)]
    step = (st["hi"] - st["lo"]) / 65535
    assert v.min() >= st["lo"] - step and v.max() <= st["hi"] + step
    assert abs(np.nanmedian(d) - np.median(synthetic_dem)) < 0.5
    assert json.loads((tmp_path / "web" / "lab" / "lab.json").read_text())["width"] == meta["width"]
    # exportación georreferenciada
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGBA", (meta["width"], meta["height"])).save(buf, "PNG")
    p = save_export(tmp_path, "prueba", buf.getvalue())
    assert p.exists() and p.with_suffix(".pgw").exists() and p.with_suffix(".prj").exists()


def test_laz_catalog_coverage(tmp_path):
    """Las hojas de la carpeta se eligen solas según la zona y se informa de la cobertura."""
    laspy = pytest.importorskip("laspy")
    from pyproj import Transformer

    from lidar_explorer.sources import laz_catalog

    def tile(name, x0, y0, size=1000, n=6000):
        rng = np.random.default_rng(int(x0 + y0) % 1000)
        hdr = laspy.LasHeader(point_format=3, version="1.2")
        hdr.scales = [0.01, 0.01, 0.01]
        hdr.offsets = [x0, y0, 0]
        las = laspy.LasData(hdr)
        las.x = rng.uniform(x0, x0 + size, n)
        las.y = rng.uniform(y0, y0 + size, n)
        las.z = np.full(n, 100.0)
        las.classification = np.full(n, 2, np.uint8)
        las.write(tmp_path / name)

    # dos hojas contiguas de 1 km (huso 30) y una lejana
    tile("PNOA_A_HU30.laz", 236000, 4080000)
    tile("PNOA_B_HU30.laz", 237000, 4080000)
    tile("PNOA_LEJOS_HU30.laz", 300000, 4100000)
    inv = Transformer.from_crs("EPSG:25830", "EPSG:4326", always_xy=True)
    w, s = inv.transform(236200, 4080200)
    e, n = inv.transform(237800, 4080800)
    bb = BBox(w, s, e, n)
    tiles = laz_catalog.scan(tmp_path)
    assert len(tiles) == 3 and (tmp_path / laz_catalog.INDEX_NAME).exists()
    cov = laz_catalog.coverage(bb, tiles, 25830)
    assert sorted(Path(f).name for f in cov.files) == ["PNOA_A_HU30.laz", "PNOA_B_HU30.laz"]
    assert cov.fraction > 0.97
    # quitando una hoja: cobertura parcial y pista de lo que falta
    cov2 = laz_catalog.coverage(bb, [t for t in tiles if "_B_" not in t.path], 25830)
    assert 0.3 < cov2.fraction < 0.7 and "237-4081" in cov2.missing_hint
    assert laz_catalog.suggested_resolution(25) == 0.5 and laz_catalog.suggested_resolution(10) == 1.0


def test_drainage_excludes_stream_not_mound(grid):
    """Un arroyo encajado no debe salir como «zanja» ni sus orillas como «muro»;
    un túmulo en la ladera sí debe sobrevivir."""
    yy, xx = np.mgrid[0:400, 0:400].astype(np.float32)
    # dos laderas que bajan hacia un valle en x=200 y todo baja hacia el sur
    dem = 100 + 0.08 * np.abs(xx - 200) - 0.03 * yy
    dem -= 1.2 * np.exp(-((xx - 200 - 15 * np.sin(yy / 40)) / 3) ** 2)  # cauce sinuoso
    d = np.hypot(xx - 80, yy - 150)
    dem += np.clip(1 - (d / 6) ** 2, 0, None)  # túmulo lejos del cauce
    dem = dem.astype(np.float32)
    mask, acc = terrain.drainage_mask(dem, RES, 20_000, 15 + 4.0)
    assert mask[200, 200 + int(15 * np.sin(200 / 40))]  # el cauce está dentro
    assert not mask[150, 80]                              # el túmulo no
    lrm = terrain.local_relief_model(dem, RES, 15)
    feats = detect.relief_anomalies(lrm, grid, slope_deg=terrain.slope(dem, RES))
    fr = detect.mask_fraction(feats, mask, grid)
    kept = [f for f, v in zip(feats, fr) if v <= 0.35]
    assert any(f["properties"]["signo"] == "positivo" and "circular" in f["properties"]["tipo"]
               for f in kept)
    assert not any("lineal" in f["properties"]["tipo"] for f in kept)


def test_fill_gaps_smooth_has_no_facets():
    from lidar_explorer.geo import fill_gaps_smooth
    yy, xx = np.mgrid[0:100, 0:100].astype(np.float32)
    true = 0.05 * xx + 0.02 * yy
    a = true.copy()
    rng = np.random.default_rng(1)
    a[rng.random(a.shape) < 0.3] = np.nan
    out = fill_gaps_smooth(a)
    assert np.isfinite(out).all()
    assert np.abs(out - true)[5:-5, 5:-5].max() < 0.05


def test_osm_infrastructure_mask(grid):
    from pyproj import Transformer
    from lidar_explorer.sources import osm

    tr = Transformer.from_crs(grid.crs, "EPSG:4326", always_xy=True)

    def ll(x, y):
        lon, lat = tr.transform(500000 + x, 4600400 - y)
        return {"lon": lon, "lat": lat}
    els = [
        {"tags": {"railway": "rail"}, "geometry": [ll(0, 200), ll(400, 200)]},
        {"tags": {"highway": "track"}, "geometry": [ll(200, 0), ll(200, 400)]},  # camino: se conserva
    ]
    m, counts = osm.infrastructure_mask(els, grid)
    assert counts == {"rail": 1}
    assert m[200, 50] and m[200 + 20, 50] and not m[200 + 40, 50]
    assert not m[50, 200]


def _camp_dem(n=800, side=300.0, rot=30.0, agger_w=8.0, h=0.5, seed=0):
    """Ladera con un recinto cuadrado de esquinas redondeadas (talud ancho y bajo)
    y una retícula de lindes estrechas alineadas con los ejes (parcelario)."""
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dem = 300 + 0.03 * xx + 0.01 * yy + np.random.default_rng(seed).normal(0, 0.04, (n, n))
    th = np.radians(rot)
    u = (xx - n / 2) * np.cos(th) + (yy - n / 2) * np.sin(th)
    v = -(xx - n / 2) * np.sin(th) + (yy - n / 2) * np.cos(th)
    r = 30.0  # radio de las esquinas
    qx, qy = np.abs(u) - (side / 2 - r), np.abs(v) - (side / 2 - r)
    outside = np.hypot(np.maximum(qx, 0), np.maximum(qy, 0)) + np.minimum(np.maximum(qx, qy), 0)
    d = np.abs(outside - r)  # distancia al perímetro redondeado
    dem += h * np.exp(-(d / (agger_w / 2.5)) ** 2)
    for k in range(50, n, 150):  # lindes: 1,5 m de ancho, 0,4 m de alto
        dem += 0.4 * np.exp(-((xx - k) / 0.6) ** 2) + 0.4 * np.exp(-((yy - k) / 0.6) ** 2)
    return dem.astype(np.float32)


def test_rectilinear_enclosure_found_and_parcels_ranked_lower():
    n = 800
    g = Grid(CRS.from_epsg(25830), from_origin(500000, 4600800, 1.0, 1.0), n, n)
    dem = _camp_dem(n)
    lrm = terrain.local_relief_model(dem, 1.0, 15)
    feats = detect.rectilinear_enclosures(lrm, g)
    assert feats, "no encuentra ningún recinto"
    top = feats[0]["properties"]
    assert top["lados"] >= 3
    assert 4 <= top["anchura_talud_m"] <= 14
    assert abs(top["orientacion_deg"] - 30) < 6 or abs(top["orientacion_deg"] - 30) > 84
    assert 200 <= top["lado_max_m"] <= 330
    assert top.get("sigue_parcelario") == "no"
    # las parcelas (estrechas y alineadas con el parcelario) no deben superarlo
    for f in feats[1:]:
        assert f["properties"]["score"] < top["score"]


def _hollow_way_dem(n=600, seed=0):
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    dem = 200 + 0.02 * xx + np.random.default_rng(seed).normal(0, 0.03, (n, n))
    cx = 300 + 60 * np.sin(yy / 70)
    dem -= 0.8 * np.exp(-((xx - cx) / 2.2) ** 2)          # camino hondo sinuoso, 5 m
    dem += np.clip(1 - (np.hypot(xx - 120, yy - 120) / 8) ** 2, 0, None)  # túmulo
    g = Grid(CRS.from_epsg(25830), from_origin(500000, 4600600, 1.0, 1.0), n, n)
    return dem.astype(np.float32), g, cx


def test_linear_paths_finds_hollow_way_not_mound():
    dem, g, _ = _hollow_way_dem()
    f = detect.linear_paths(terrain.local_relief_model(dem, 1.0, 15), g)
    assert len(f) == 1
    p = f[0]["properties"]
    assert p["perfil"] == "hundido" and p["longitud_m"] > 500 and 3 < p["anchura_m"] < 9


def test_paths_classified_against_osm():
    from lidar_explorer.analysis import paths
    from pyproj import Transformer
    dem, g, cx = _hollow_way_dem()
    f = detect.linear_paths(terrain.local_relief_model(dem, 1.0, 15), g)
    tr = Transformer.from_crs(g.crs, "EPSG:4326", always_xy=True)
    rows = np.arange(0, 600, 10)
    lon, lat = tr.transform(500000 + cx[rows, 0] + 0.5, 4600600 - rows - 0.5)
    osm_way = {"type": "Feature", "properties": {},
               "geometry": {"type": "LineString", "coordinates": list(map(list, zip(lon, lat)))}}
    paths.classify(f, [osm_way], g, {}, None)
    assert f[0]["properties"]["clase"] == "actual"
    paths.classify(f, [], g, {}, None)
    assert f[0]["properties"]["clase"].startswith("antiguo / perdido")


def test_pick_cutoff_layer():
    from lidar_explorer import config
    from lidar_explorer.analysis import paths
    assert paths.pick_cutoff_layer(2005, config.OVERLAYS) == "pnoa2004"
    assert paths.pick_cutoff_layer(2003, config.OVERLAYS) == "sigpac"
    assert paths.pick_cutoff_layer(1900, config.OVERLAYS) is None


def test_recent_works_mask_finds_new_building_not_field_tone():
    from lidar_explorer.analysis import paths
    rng = np.random.default_rng(1)
    old = rng.integers(90, 110, (3, 300, 300)).astype(np.uint8)
    old[1] += 30                                   # campo verde
    new = old.copy()
    new[:, :, :150] = (new[:, :, :150] * 1.1).astype(np.uint8)   # otra cosecha: cambia el tono
    new[:, 100:160, 200:260] = 240                 # nave nueva (60 x 60 m)
    m = paths.recent_works_mask(old, new, np.ones((300, 300), bool), 1.0)
    assert m[130, 230] and m[100:160, 200:260].mean() > 0.8
    assert m[:, :150].mean() < 0.05


def test_sheet_status_green_have_red_missing():
    from lidar_explorer.sources import laz_catalog as lc
    from pyproj import Transformer
    epsg = 25830
    t = lc.Tile("a.laz", 1, 0, epsg, 500000, 4600000, 501000, 4601000, 10_000_000)
    tr = Transformer.from_crs(f"EPSG:{epsg}", "EPSG:4326", always_xy=True)
    w, s = tr.transform(500200, 4600200)
    e, n = tr.transform(501800, 4600800)
    st = lc.sheet_status(BBox(w, s, e, n), [t], epsg)
    assert {x["key"]: x["have"] for x in st} == {"500-4601": True, "501-4601": False}


def test_lidar_trees_counts_crowns():
    from lidar_explorer.analysis import trees
    n = 200
    yy, xx = np.mgrid[0:n, 0:n].astype(np.float32)
    veg = np.zeros((n, n), np.float32)
    centers = [(40, 40), (40, 120), (150, 80), (100, 170)]
    for r, c in centers:
        veg = np.maximum(veg, 6 * np.clip(1 - np.hypot(yy - r, xx - c) / 4, 0, None))
    g = Grid(CRS.from_epsg(25830), from_origin(500000, 4600200, 1.0, 1.0), n, n)
    t = trees.lidar_trees(veg, g)
    assert len(t["x"]) == 4
    assert np.all((t["d"] > 4) & (t["d"] < 10)) and np.all(t["h"] > 4)


def test_plantation_grid_vs_natural_wood():
    from lidar_explorer.analysis import trees
    rng = np.random.default_rng(0)
    gx, gy = np.meshgrid(np.arange(0, 200, 7.0), np.arange(0, 200, 7.0))
    gx, gy = gx.ravel() + rng.normal(0, 0.4, gx.size), gy.ravel() + rng.normal(0, 0.4, gy.size)
    # bosque natural: mismo número de árboles, sin rejilla (separación mínima 4 m)
    pts = []
    while len(pts) < gx.size:
        p = rng.uniform(400, 600, 2)
        if all(np.hypot(*(p - q)) > 4.5 for q in pts[-200:]):
            pts.append(p)
    wx, wy = np.array(pts).T
    m, polys = trees.plantations(np.r_[gx, wx], np.r_[gy, wy])
    assert m[:gx.size].mean() > 0.8 and m[gx.size:].mean() < 0.2 and len(polys) == 1


def test_tree_row_found_not_scatter_nor_wood():
    from lidar_explorer.analysis import trees
    rng = np.random.default_rng(1)
    t = np.arange(0, 150, 9.0)
    rx, ry = 1000 + t * 0.8, 1000 + t * 0.6 + rng.normal(0, 0.8, t.size)   # linde de 15 árboles
    sx, sy = rng.uniform(1300, 1700, 60), rng.uniform(1300, 1700, 60)       # dispersos
    al = trees.alignments(np.r_[rx, sx], np.r_[ry, sy])
    assert len(al) == 1 and len(al[0]["idx"]) >= 12 and al[0]["length"] > 110


def test_tree_history_old_gone_recent():
    from lidar_explorer.analysis import trees
    now = {"x": np.array([0.0, 100.0]), "y": np.array([0.0, 0.0])}
    p1956 = {"x": np.array([1.5, 300.0]), "y": np.array([1.0, 0.0]), "r": np.array([3.0, 3.0])}
    cls, years, gone = trees.history(now, {1956: p1956})
    assert cls == ["viejo", "reciente"] and years[0] == "1956"
    assert len(gone["x"]) == 1 and gone["x"][0] == 300.0


def test_cnig_sheet_helpers():
    from lidar_explorer.sources import laz_catalog as lc
    assert lc.key_2c("765-4083") == "764-4084" and lc.key_2c("764-4082") == "764-4082"
    assert lc.cnig_queries("765-4082", 29, "3C") == ["765-4082-H29", "765-4082"]
    rows = ["PNOA-2024-AND-765-4082-H29-NPC01.laz", "PNOA-2024-AND-765-4082-H29-NPC02.LAZ",
            "PNOA-2025-CYL-765-4082-H30-NPC02.LAZ", "PNOA-2024-AND-1765-4082-H29-NPC02.LAZ"]
    assert lc.best_cnig_row(rows, "765-4082", 29, "3C") == 1
    rows2 = ["PNOA-2020-AND-764-4084-ORT-CLA-IRC.LAZ", "PNOA-2020-AND-764-4084-ORT-CLA-RGB.LAZ"]
    assert lc.best_cnig_row(rows2, "765-4083", 29, "2C") == 1
    assert lc.best_cnig_row(rows2, "770-4083", 29, "2C") == -1
