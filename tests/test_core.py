import numpy as np
import pytest
from rasterio.crs import CRS
from rasterio.transform import from_origin

from lidar_explorer.analysis import change, detect, terrain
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
