# LiDAR Explorer

Programa de escritorio (Windows / Linux) para **prospección arqueológica remota**:
navegas un mapa, seleccionas una zona y el programa

1. obtiene el **MDT LiDAR** (IGN en línea, nube de puntos LAZ del PNOA o GeoTIFF local),
2. calcula **visualizaciones de relieve** (sombreados, LRM, SVF, apertura, VAT…),
3. **detecta anomalías** (túmulos, hoyos, fosos, muros, caminos, recintos circulares),
4. descarga **fotografía aérea histórica** (vuelo americano 1956, Interministerial, Nacional, PNOA…)
   y la **compara con la ortofoto actual** para localizar elementos desaparecidos y realzar marcas de cultivo,
5. **cruza las evidencias** y ordena los candidatos por puntuación,
6. lo muestra todo como **capas combinables** sobre el mapa (opacidad, modos de fusión, cortinilla).

Esquema: [docs/flujo.txt](docs/flujo.txt).

## Instalación

Requiere Python 3.10+.

```bash
git clone <este repo> && cd lidar-explorer
python -m venv .venv
# Linux
.venv/bin/pip install -e .
.venv/bin/python run.py
# Windows
.venv\Scripts\pip install -e .
.venv\Scripts\python run.py
```

Ejecutable autónomo (sin Python instalado): `scripts/build_windows.bat` o `scripts/build_linux.sh`
(PyInstaller; genera `dist/LidarExplorer/`).

## Uso

1. Busca un lugar (nombre o `lat, lon`) en la barra superior del mapa.
2. **▭ Seleccionar zona** y arrastra un rectángulo (máx. 40 km²; lo razonable son 0,5–5 km²).
3. Elige la fuente del MDT y las fotos históricas a comparar. **▶ Analizar zona**.
4. Al terminar aparece un grupo «Resultado: …» en el panel de capas y la pestaña **Candidatos**
   (clic en una fila → el mapa vuela al candidato; clic en un polígono → selecciona la fila).

### Combinar capas

Cada capa del panel derecho tiene casilla, opacidad y ⚙ con:

- **fusión** (`multiply`, `overlay`, `soft-light`, `screen`, `difference`…): p. ej. VAT o sombreado en
  `multiply` sobre la ortofoto de 1956 muestra relieve y foto a la vez;
- **▲** traer al frente;
- **⇔ cortinilla**: compara esa capa con lo que hay debajo arrastrando la barra vertical;
- **⌖** zoom a la capa.

Menú *Archivo*: abrir análisis anteriores, cargar cualquier GeoTIFF local en el visor,
añadir **capas WMS personalizadas** (se recuerdan entre sesiones).

### Línea de comandos (sin interfaz)

```bash
python -m lidar_explorer.cli --bbox -2.452 41.806 -2.438 41.815 --name numancia
python -m lidar_explorer.cli --bbox ... --dem local_laz --files PNOA_*.laz --res 0.5
```

## Fuentes de datos

| Fuente | Qué es | Cobertura |
|---|---|---|
| IGN MDT05 (WCS) | MDT 5 m derivado del LiDAR PNOA, descarga automática | España |
| LAZ PNOA-LiDAR | Nube de puntos clasificada, 0,5–2 pt/m² (1ª cob.) o ≥5 pt/m² (2ª/3ª cob.) | España, descarga manual en el [CNIG](https://centrodedescargas.cnig.es/CentroDescargas/lidar) |
| MDT GeoTIFF | Cualquier MDT (p. ej. MDT02 del CNIG, LiDAR de otros países) | Lo que cargues |
| AWS Terrain Tiles | MDT global ~10–30 m | Mundial (solo grandes estructuras) |
| PNOA histórico (WMS IGN) | Americano B 1956-57, Interministerial 1973-86, Nacional 1981-86, OLISTAT, SIGPAC, PNOA 2004-2024 | España |
| Cartografía histórica | Minutas IGN (1870-1950), MTN25/MTN50 1ª edición, Catastro | España |
| Mapas base | PNOA actual, Esri World Imagery, OSM, OpenTopoMap | Mundial |

**Importante sobre el MDT05 en línea:** el WCS del IGN devuelve en algunas zonas valores
cuantizados a 1 m (aspecto «escalonado» en curvas). El programa lo detecta, avisa y suaviza,
pero para estructuras sutiles (< 1 m) usa **LAZ PNOA-LiDAR** (mejor) o el **MDT02**:
descárgalos del CNIG para tu hoja y elige «Nube de puntos LAZ/LAS local» o «MDT GeoTIFF local».
Con LAZ, se rasteriza solo la clase 2 (suelo) y además se genera la capa MDS-MDT
(altura de vegetación/edificios).

## Productos generados

En la carpeta de salida (`~/LidarExplorer/AAAAMMDD_HHMMSS_nombre/`):

- `raster/*.tif` — GeoTIFF georreferenciados (UTM ETRS89) de cada producto: ábrelos en QGIS.
- `candidatos.geojson` — polígonos con tipo, área, amplitud, circularidad, elongación,
  orientación, score, apoyos de otras fuentes y `score_total`.
- `informe.html` — informe autónomo con miniaturas, tabla de candidatos y parámetros.
- `web/*.png`, `proyecto.json` — para reabrir el resultado en el programa.

### Visualizaciones de relieve

| Capa | Útil para |
|---|---|
| Sombreado 315° / multidireccional | Lectura general; el multidireccional no oculta estructuras alineadas con la luz |
| Pendiente | Taludes, terrazas, bordes de plataformas |
| LRM (relieve local) | Microrrelieve: rojo = sobreelevado (túmulos, muros), azul = rehundido (fosos, hoyos) |
| Relieve multiescala | Equilibra estructuras pequeñas y grandes |
| Sky-View Factor | Fosos, caminos hundidos, depresiones (oscuros) |
| Apertura +/− | Crestas, muros / vaguadas, zanjas |
| VAT | Composición arqueológica (sombreado + pendiente + SVF + apertura) |
| MDS-MDT | Altura de vegetación (solo con LAZ) |

### Detección automática

- **Anomalías de relieve**: umbral robusto (k·σ por MAD) sobre el LRM, filtrado por área y pendiente,
  clasificación por forma: *circular* (túmulo/hoyo), *lineal* (muro/zanja/camino),
  *rectangular* (posible estructura), *irregular*.
- **Recintos circulares**: transformada de Hough sobre bordes del LRM (radios 6–60 m).
- **Cambios foto histórica → actual**: igualado de histograma, corregistro subpíxel por correlación
  de fase (corrige errores de georreferenciación de varios metros), mapa de disimilitud estructural (SSIM)
  expresado como z-score robusto (resalta lo *anómalamente* distinto, no la rotación de cultivos).
- **Realce de marcas** (cultivo/suelo/humedad) en cada foto histórica: diferencia de gaussianas 1,5–12 m.
- **Fusión**: cada candidato LiDAR suma apoyos si coincide con cambio o marcas en fotos históricas
  (`score_total = score × (1 + 0,25·nº apoyos)`).

> Los candidatos son **hipótesis para revisar**, no yacimientos. Habrá muchos falsos positivos
> (majanos, balsas, linderos, caminos recientes, artefactos del MDT). Ajusta *Sensibilidad*,
> *Radio LRM* (algo mayor que el tamaño de lo que buscas) y áreas mín./máx.

## Estructura

```
lidar_explorer/
  config.py            catálogo de capas (mapas base, WMS históricos) y fuentes de MDT
  geo.py               BBox, rejillas UTM, rásteres, reproyección
  render.py            paletas y PNG reproyectados a Web Mercator para el visor
  cli.py               análisis sin interfaz
  sources/
    dem.py             MDT05 IGN (WCS ArcGrid), AWS Terrarium, GeoTIFF local
    pointcloud.py      LAZ/LAS → MDT (clase 2) y MDS
    imagery.py         WMS → ráster RGB en la rejilla de análisis
  analysis/
    terrain.py         sombreados, pendiente, LRM, SVF, apertura, VAT
    detect.py          anomalías, Hough, polígonos
    change.py          comparación de fotos históricas y realce de marcas
    pipeline.py        orquestación, fusión de evidencias, salida
    report.py          informe HTML
  gui/
    main_window.py     ventana Qt (PySide6), hilo de análisis, tabla de candidatos
    web/map.html       visor Leaflet: capas, fusión, cortinilla, selección, búsqueda
tests/                 pruebas con MDT, nube LAZ e imágenes sintéticas
```

Tests: `pip install pytest && pytest`.

## Ideas para seguir

- Descarga automática de hojas LAZ del CNIG por cuadrícula.
- Clasificador de aprendizaje automático entrenado con yacimientos conocidos (inventarios autonómicos).
- Fotogramas originales del vuelo americano (Fototeca CNIG) con georreferenciación asistida.
- Índices espectrales (NDVI) con Sentinel-2 para marcas de cultivo.
- Exportar candidatos a GPX para campo.
