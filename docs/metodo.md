# LiDAR Explorer: cómo funciona por dentro

Detalle técnico de los métodos. Para usar el programa basta el [README](../README.md).

## LiDAR PNOA: resolución y huecos

Fuente «LiDAR PNOA (nube LAZ…)»: el programa usa solo las hojas de tu **carpeta LiDAR**
(`~/LidarExplorer/lidar` por defecto) que tocan la zona, leyendo sus cabeceras, y elige la
resolución por densidad total de la nube (≥ 20 pt/m² → 0,5 m; 2–20 pt/m² → 1 m). Solo ~40 %
de los puntos son suelo: con 10 pt/m² hay ~4 de suelo y a 0,5 m un cuarto de las celdas
quedaría vacío, rellenado con relieve inventado. Los huecos se rellenan con una superficie
suave (convolución normalizada), no con facetas. Bajo el botón verás qué % de la zona cubren.

| Cobertura PNOA-LiDAR | pt/m² | Precisión Z | MDT útil |
|---|---|---|---|
| 1ª (2009-15) | 0,5 | 20 cm | 2–5 m (es la base del MDT05) |
| 2ª (2015-21; Andalucía 2020-21) | 0,5–2 (≈1,5) | 15 cm | 1 m |
| 3ª (2022-…) | 5 | ~10 cm | 0,5 m |

Con LAZ conviene zonas de 1–3 km²: a 0,5 m, 4 km² son 16 Mpx.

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

## Visualizaciones de relieve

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

## Detección automática y puntuación

- **Cauces y vaguadas**: acumulación de flujo D8 sobre el MDT sin sumideros (*priority-flood*).
  Donde drenan ≥ 2 ha hay cauce; la franja de ±(radio LRM + 4 m), mayor en ríos grandes, se
  excluye: el lecho saldría como «zanja» y las orillas como «muro». Capa «Cauces, agua
  y huecos (excluidos)» para ver lo quitado; los descartados quedan en `descartados.geojson`.
  En llano solo cuenta como cauce lo que está encajado ≥ 15 cm respecto a su entorno.
- **Agua y huecos** (solo LAZ): zonas ≥ 150 m² sin ningún punto de suelo (el láser no
  vuelve del agua; edificios, vegetación cerrada) son MDT interpolado y se excluyen.
- **Infraestructura moderna (OpenStreetMap)**: franja alrededor de carreteras (35 m autovía …
  7 m servicio), vías de tren, canales y acequias, edificios y orillas de láminas de agua. Se
  descarga solo el rectángulo de la zona (Overpass, con réplicas); sin red se avisa y se sigue.
  Los caminos rurales y vías abandonadas **no** se excluyen: pueden ser antiguos.
- **Líneas largas y rectas** (> 150 m): terraplenes de vía/carretera, linderos, acequias;
  se marcan como «probable infraestructura» y puntúan menos.
- **Anomalías de relieve**: umbral robusto (k·σ por MAD, 2,5 por defecto) sobre el LRM, amplitud
  ≥ 15 cm (ruido vertical del LiDAR), sin tocar el borde de la zona (el filtro fabrica falsos
  muros ahí), filtrado por área y pendiente,
  clasificación por forma: *circular* (túmulo/hoyo), *lineal* (muro/zanja/camino),
  *rectangular* (posible estructura), *irregular*.
- **Recintos rectilíneos** (campamentos, recintos): crestas y surcos tenues del LRM →
  esqueleto → tramos rectos (Hough probabilística, se unen los colineales) → esquinas en
  ángulo recto con tolerancia para esquinas redondeadas. La **anchura** separa un talud
  (≥ 4 m) de una linde o pared (1–2 m); las lindes estrechas dan la orientación del
  parcelario y el recinto que la sigue puntúa la mitad. 2 lados («L») puntúan poco, 3–4
  lados mucho. No se recortan por el máximo de candidatos.
- **Caminos** (botón «〰 Caminos» o tecla **K**; leyenda con una casilla por clase):
  franjas largas y estrechas del LRM (1,5–12 m de ancho, ≥ 60 m), hundidas (camino hondo,
  cañada) o elevadas (calzada, terraplén), aunque se curven. Cada tramo se colorea:
  - amarillo **actual**: coincide ≥ 60 % con un camino o carretera de OpenStreetMap;
  - naranja **antiguo, visible en foto antigua**: no está en OSM y se distingue en una foto
    anterior a 1960 (línea frente a bandas paralelas a 6–14 m, ≥ 1,2σ);
  - morado **antiguo / perdido**: solo lo ve el relieve.
  Los caminos de OSM se dibujan en azul para comparar. Capas `caminos_*.geojson` y
  `osm_caminos.geojson`. Las lindes de parcela y los bordes de cantera también dan líneas
  moradas: compara con la foto.
- **Árboles** (botón «🌳 Árboles» o tecla **T**; solo con LAZ para los de hoy):
  - copas una a una desde la vegetación clasificada del LiDAR (clases 3–5): altura y
    diámetro de copa;
  - copas en cada foto histórica (manchas oscuras compactas de 3–12 m) y masa arbolada
    (en el bosque cerrado de 1956 no se separan copas, pero se ve la mancha oscura);
  - historia de cada árbol: **viejo** (ya en una foto anterior a 1960), **desaparecido**
    (en la foto antigua y hoy no), **reciente**;
  - **plantaciones regulares** (olivar, frutal, chopera; hoy y antiguas): vecinos a
    distancias parecidas *y* en dos direcciones perpendiculares; un bosque natural no;
  - **filas de árboles** fuera de plantaciones: al menos 5 árboles alineados a ±2,5 m, sin
    huecos de más de 20 m y con muchos menos árboles en bandas paralelas a ±7 y ±14 m (así
    no sale cualquier recta dentro de un bosque). Si la mitad son viejos o desaparecidos y
    no van junto a un camino actual: **fila antigua, probable linde o camino**.
  Además las copas de las fotos ya no cuentan como «marcas» de yacimiento, y los candidatos
  bajo arbolado (relieve en parte interpolado) puntúan un 30 % menos (capa «Arbolado»).
- **Ignorar obras recientes** («Ignorar obras posteriores a», 2005 por defecto): se descarga la
  ortofoto más reciente anterior a ese año (PNOA 2004, SIGPAC 2000…) y se compara con la
  actual por color y textura a escala de 8 m; las manchas ≥ 1000 m² que cambiaron (naves,
  balsas, canteras, desmontes) se excluyen de candidatos y caminos (capa «Obras posteriores
  a …»). Además las fotos antiguas se comparan con esa foto de corte, no con la actual, para
  que una obra reciente no cuente como «cambio». Al mínimo (1999) se desactiva.
- **Recintos circulares**: transformada de Hough sobre bordes del LRM (radios 6–60 m).
- **Cambios foto histórica → actual**: igualado de histograma, corregistro subpíxel por correlación
  de fase (corrige errores de georreferenciación de varios metros), mapa de disimilitud estructural (SSIM)
  expresado como z-score robusto (resalta lo *anómalamente* distinto, no la rotación de cultivos).
- **Realce de marcas** (cultivo/suelo/humedad) en cada foto histórica: diferencia de gaussianas 1,5–12 m.
- **Fusión**: cada candidato LiDAR suma apoyos si coincide con cambio o marcas en fotos históricas
  con **más peso para lo anterior a 1960**: `score_total = score × (1 + bonus)`, donde
  - marcas en una foto anterior a 1960 (el candidato se distingue de un anillo de 3–10 m a
    su alrededor; 1,5σ → 0, 3σ → +0,8): ya existía antes de la mecanización;
  - algo que existía en la foto antigua y hoy no: +0,5;
  - marcas en fotos posteriores: hasta +0,2; cambio foto→actual sobre un candidato LiDAR:
    +0,1 (ambiguo: suele ser obra moderna).
  La columna «Antes de 1960» de la tabla dice por qué. Se muestran los 150 mejores.
  Las copas de árbol detectadas en cada foto no cuentan como marcas.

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
    pointcloud.py      LAZ/LAS → MDT (clase 2), MDS y altura de vegetación (clases 3–5)
    laz_catalog.py     hojas LAZ de la carpeta: cobertura, densidad, hojas que faltan
    osm.py             OpenStreetMap (Overpass): infraestructura y caminos actuales
    imagery.py         WMS → ráster RGB en la rejilla de análisis
  analysis/
    terrain.py         sombreados, pendiente, LRM, SVF, apertura, VAT
    detect.py          anomalías, recintos rectilíneos, caminos del relieve, Hough
    paths.py           clasificación de caminos y máscara de obras recientes
    trees.py           copas LiDAR y en fotos, historia, plantaciones, filas de árboles
    lab.py             datos del estudio de relieve en vivo
    change.py          comparación de fotos históricas y realce de marcas
    pipeline.py        orquestación, fusión de evidencias, salida
    report.py          informe HTML
  gui/
    main_window.py     ventana Qt (PySide6), hilo de análisis, tabla de candidatos
    relief_panel.py    pestaña «Relieve»: controles nativos del estudio (habla con lab.js)
    lidar_download.py  asistente de descarga del CNIG (navegador embebido)
    web/map.html       visor Leaflet: capas, fusión, cortinilla, zona editable, búsqueda
    web/lab.js         estudio de relieve en WebGL
tests/                 pruebas con MDT, nube LAZ e imágenes sintéticas
```

Tests: `uv run pytest` (o `pip install pytest && pytest`).
