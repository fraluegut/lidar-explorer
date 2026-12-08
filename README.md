# LiDAR Explorer

**Prospección arqueológica remota con LiDAR y fotografía aérea histórica.**

[![CI](https://github.com/fraluegut/lidar-explorer/actions/workflows/ci.yml/badge.svg)](https://github.com/fraluegut/lidar-explorer/actions/workflows/ci.yml)
![coverage](https://img.shields.io/badge/coverage-54%25-yellow)
![plataforma](https://img.shields.io/badge/plataforma-Windows%20%7C%20Linux-orange)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![datos](https://img.shields.io/badge/datos-IGN%20%C2%B7%20CNIG%20%C2%B7%20PNOA-8a2be2)
[![license](https://img.shields.io/badge/license-GPL--3.0--or--later-blue)](LICENSE)

**Prospección arqueológica desde el ordenador.** Eliges una zona en el mapa y el programa
busca en el relieve LiDAR y en las fotos aéreas antiguas (desde el vuelo americano de 1956)
lo que podría ser un yacimiento: túmulos, fosos, recintos, caminos perdidos, filas de
árboles que marcan lindes antiguas… y te lo ordena de más a menos prometedor.

Funciona en Windows y Linux, con datos públicos de España (IGN, CNIG, PNOA).

![Resultado de un análisis: candidatos sobre el relieve LiDAR](docs/img/01_resultado.jpg)

> Lo que encuentra son **pistas para revisar**, no yacimientos confirmados. Siempre hay que
> mirarlas con calma y, si interesan, comprobarlas en el campo.

---

## Índice

1. [Instalar y abrir](#1-instalar-y-abrir)
2. [Tu primer análisis en 4 pasos](#2-tu-primer-análisis-en-4-pasos)
3. [Revisar los candidatos](#3-revisar-los-candidatos)
4. [Estudio de relieve](#4-estudio-de-relieve)
5. [Caminos: actuales, antiguos y perdidos](#5-caminos-actuales-antiguos-y-perdidos)
6. [Árboles: viejos, desaparecidos y filas](#6-árboles-viejos-desaparecidos-y-filas)
7. [Conseguir el LiDAR de máximo detalle](#7-conseguir-el-lidar-de-máximo-detalle)
8. [Qué se guarda](#8-qué-se-guarda)
9. [Preguntas frecuentes](#9-preguntas-frecuentes)
10. [Ayuda y contacto](#10-ayuda-y-contacto)

---

## 1. Instalar y abrir

### Qué necesitas

- Windows 10/11 o Linux (también WSL2 en Windows).
- Unos 2 GB libres (el programa y sus librerías) más espacio para los análisis
  (cada uno ocupa entre 50 y 500 MB).
- Conexión a internet: el programa descarga el relieve, las fotos aéreas y OpenStreetMap.
- **uv**, que se encarga de instalar Python y todo lo demás. No hace falta instalar Python
  por separado.

### Paso 1: instalar uv (solo la primera vez)

**Windows**: abre *PowerShell* y pega:

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

**Linux / WSL**: abre una terminal y pega:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Cierra y vuelve a abrir la terminal para que reconozca el comando `uv`.

### Paso 2: descargar el programa

Con git:

```bash
git clone https://github.com/fraluegut/lidar-explorer.git
cd lidar-explorer
```

Sin git: en la página del repositorio pulsa **Code → Download ZIP**, descomprímelo y abre
una terminal dentro de la carpeta `lidar-explorer`.

### Paso 3: abrir el programa

```bash
uv run lidar-explorer
```

La primera vez tarda unos minutos porque instala las librerías; las siguientes abre en
segundos. Para abrir directamente un análisis anterior:
`uv run lidar-explorer ruta/del/resultado`.

### Actualizar

```bash
cd lidar-explorer
git pull
uv run lidar-explorer
```

### Comprobar que todo funciona (opcional)

```bash
uv run pytest
```

Debe terminar con `passed` y ningún `failed`.

<details>
<summary>Si usas Linux/WSL como <b>root</b></summary>

El visor del mapa es un Chromium, que no arranca como root con su protección (sandbox).
Lo recomendable es usar un usuario normal. Si aun así quieres usar root, añade una vez a tu
`~/.bashrc`:

```bash
export QTWEBENGINE_CHROMIUM_FLAGS=--no-sandbox
```
</details>

<details>
<summary>Sin uv, o como ejecutable</summary>

```bash
python -m venv .venv
.venv/bin/pip install -e .        # Windows: .venv\Scripts\pip install -e .
.venv/bin/python run.py           # Windows: .venv\Scripts\python run.py
```

Ejecutable sin Python: `scripts/build_windows.bat` o `scripts/build_linux.sh`
(genera `dist/LidarExplorer/`).
</details>

---

## 2. Tu primer análisis en 4 pasos

![Pestaña Análisis y zona con las hojas LiDAR](docs/img/02_zona.jpg)

1. **Busca el sitio**: escribe un pueblo o unas coordenadas (`38.24, -6.88`) en la barra
   de arriba del mapa.
2. **Marca la zona**: pulsa **▭ Zona** y arrastra un rectángulo. Lo razonable es entre
   0,5 y 5 km² (máximo 40).
   Puedes **agrandarla o moverla** después: arrastra las esquinas, los lados o el ✥ del centro.
3. **Elige el relieve** en la pestaña *Análisis*:
   - *IGN MDT05*: se descarga solo, sirve para estructuras grandes (5 m por píxel).
   - *LiDAR PNOA (LAZ)*: máximo detalle (0,5–1 m). Hay que descargar las hojas
     ([apartado 7](#7-conseguir-el-lidar-de-máximo-detalle)).
     El mapa pinta la cuadrícula de hojas: **verde** las que ya tienes, **rojo** las que faltan.
4. **Pulsa ▶ Analizar** (en el recuadro de arriba del mapa o en el panel). Tarda unos
   minutos: descarga fotos de 1956, 1973-86 y 1981-86, OpenStreetMap, y lo cruza todo.
   Si faltan hojas, el botón se vuelve rojo y dice **⬇ Descargar N hojas**.

Las opciones del panel ya vienen bien puestas. Las más útiles:

| Opción | Para qué |
|---|---|
| **Exigencia** | Más alta = menos candidatos y más claros |
| **Ignorar ríos, arroyos y vaguadas** | Que un cauce no salga como «foso» ni su orilla como «muro» |
| **Ignorar carreteras, vías y edificios** | Quita terraplenes y cunetas modernas (datos de OpenStreetMap) |
| **Ignorar obras posteriores a** (2005) | Lo construido después de ese año (naves, balsas, canteras) no cuenta |
| **Caminos** y **Árboles** | Análisis extra, explicados abajo |

---

## 3. Revisar los candidatos

![Candidato seleccionado con su ficha](docs/img/03_candidato.jpg)

La pestaña **Candidatos** lista lo encontrado, ordenado por puntuación.

- **Clic en una fila** → el mapa vuela hasta él y abre su ficha.
- **Clic en un polígono** del mapa → se selecciona su fila.
- La columna **Antes de 1960** dice si ya se veía en el vuelo de 1956: es la mejor señal de
  que es antiguo y no una obra moderna.
- Colores: **rojo** = elevado (túmulo, muro, terraplén), **azul** = hundido (foso, hoyo,
  camino hondo), **naranja** = cambio respecto a una foto antigua.

Botones de la barra superior del mapa:

| Botón | Qué hace |
|---|---|
| **🗺 Solo mapa** | Aparta todo lo analizado para ver el mapa limpio o poner otra capa encima. Pulsa otra vez para recuperarlo. |
| **◎ Candidatos** (tecla C) | Muestra u oculta los candidatos |
| **〰 Caminos** (tecla K) | Ver [apartado 5](#5-caminos-actuales-antiguos-y-perdidos) |
| **🌳 Árboles** (tecla T) | Ver [apartado 6](#6-árboles-viejos-desaparecidos-y-filas) |
| **✕ Quitar** | Quita el resultado del visor (no borra nada) |
| **Capas** (derecha) | Todas las capas, con opacidad, modo de fusión y cortinilla ⇔ para comparar |

**Abrir informe** genera una página con la tabla y miniaturas, para compartir o imprimir.

---

## 4. Estudio de relieve

![Pestaña Relieve con la vista «Fosos y caminos hundidos»](docs/img/04_relieve.jpg)

La pestaña **Relieve** convierte el LiDAR en una imagen que puedes «iluminar» a tu gusto,
al instante, como si movieras una linterna sobre el terreno.

- **Vistas rápidas** (teclas `1`–`9`): luz rasante, VAT, fosos y caminos hundidos,
  túmulos y muros, foto de 1956 sobre el relieve, DStretch…
- **Luz**: mueve el azimut y la altura del sol. Mantén `L` y mueve el ratón para llevar
  la luz con el cursor; `R` la hace girar sola.
- **Exageración**: agranda las diferencias de altura (hasta ×32) para ver lo muy sutil.
- **Capas**: cada una con su casilla, **S** para verla sola, opacidad y modo de mezcla.
- **Foto aérea**: actual, 1956, 1973-86 o 1981-86, con realce **DStretch** de color.
- **PNG**: exporta la vista georreferenciada (se abre en QGIS).

Pulsa `?` sobre el mapa para ver todos los atajos.

---

## 5. Caminos: actuales, antiguos y perdidos

![Caminos detectados en el relieve, por colores](docs/img/05_caminos.jpg)

Pulsa **〰 Caminos**. El programa busca en el relieve franjas largas y estrechas, hundidas
(camino hondo, cañada) o elevadas (calzada), y las colorea:

| Color | Significado |
|---|---|
| 🟨 amarillo | **Actual**: coincide con un camino o carretera de OpenStreetMap |
| 🟧 naranja | **Antiguo**: no existe hoy, pero se ve en una foto anterior a 1960 |
| 🟪 morado | **Perdido**: solo lo ve el relieve |
| 🟦 azul | Caminos actuales de OpenStreetMap, para comparar |

La leyenda de abajo a la derecha permite encender y apagar cada tipo. Ojo: las lindes de
parcela y los bordes de canteras también pueden salir en morado; compara con la foto.

---

## 6. Árboles: viejos, desaparecidos y filas

![Árboles viejos y desaparecidos, plantaciones y filas antiguas](docs/img/06_arboles.jpg)

Pulsa **🌳 Árboles** (requiere LiDAR PNOA). El programa localiza cada árbol de hoy en el
LiDAR y lo busca en las fotos antiguas:

| Color | Significado |
|---|---|
| 🟩 verde oscuro | **Árbol viejo**: ya estaba antes de 1960 |
| 🟧 naranja | **Desaparecido**: estaba en la foto antigua y hoy no |
| 🟢 verde claro | **Reciente** (oculto por defecto) |
| 🟨 amarillo / naranja (contorno) | **Plantación** regular de hoy / de la foto antigua |
| 🩵 cian | **Fila de árboles antigua**: suele marcar una linde o un camino viejo |

Para qué sirve:

- Una fila de encinas viejas en mitad de un campo suele ser el rastro de una **linde o
  camino antiguo**.
- Los árboles sueltos de 1956 ya **no se confunden con marcas** de yacimiento.
- Bajo arbolado denso el LiDAR ve poco suelo: esos candidatos **puntúan menos**.

---

## 7. Conseguir el LiDAR de máximo detalle

El MDT05 que se descarga solo es suficiente para lo grande, pero lo sutil (un túmulo de
30 cm, un foso colmatado) necesita las **hojas LiDAR del PNOA** en formato LAZ.

1. En *Análisis*, fuente **LiDAR PNOA (nube LAZ)**.
2. Marca la zona: las hojas que faltan salen en **rojo**.
3. Pulsa **⬇ Descargar N hojas**. Se abre el asistente con la web oficial del CNIG.

![Asistente de descarga: hojas de la zona y fila que hay que descargar](docs/img/07_descarga.jpg)

4. El asistente busca solo la primera hoja que falta y **resalta en amarillo** la fila que
   hay que descargar. Pulsa el icono **⬇** de esa fila (la primera vez, acepta la licencia).
5. El fichero se guarda solo en tu carpeta LiDAR, la hoja se pone **verde** y el asistente
   pasa a la siguiente. Cuando estén todas, pulsa **Listo**.

Si una hoja aún no está publicada en la 3ª cobertura, el asistente la busca en la 2ª.
La web del CNIG es lenta: puede tardar hasta un minuto en aparecer. Si no carga, usa
**Abrir en mi navegador** y mueve después los `.laz` a la carpeta LiDAR.

> El programa no descarga por su cuenta: el CNIG protege las descargas con captcha, así que
> el clic en ⬇ lo das tú. El asistente solo te lleva a la fila correcta.

| Cobertura PNOA | Puntos/m² | Detalle del relieve |
|---|---|---|
| 1ª (2009-15) | 0,5 | 2–5 m |
| 2ª (2015-21) | 0,5–2 | 1 m |
| 3ª (2022-…) | 5 | 0,5 m |

Con LAZ conviene trabajar con zonas de 1 a 3 km².

---

## 8. Qué se guarda

Cada análisis crea una carpeta en `~/LidarExplorer/` con:

| Fichero | Qué es | Abrir con |
|---|---|---|
| `informe.html` | Resumen con tabla y miniaturas | Navegador |
| `candidatos.geojson` | Los candidatos con todos sus datos | QGIS, Google Earth Pro |
| `caminos_*.geojson`, `arb_*.geojson` | Caminos y árboles por clase | QGIS |
| `raster/*.tif` | Relieve, fotos y mapas de cambio georreferenciados | QGIS |
| `proyecto.json` | Para reabrir el análisis (*Archivo → Abrir resultado anterior*) | El programa |

---

## 9. Preguntas frecuentes

**No veo nada en el relieve.** Con el MDT05 (5 m) lo pequeño no aparece: usa LAZ PNOA.
Prueba también otras vistas rápidas y sube la exageración.

**Salen muchísimos candidatos.** Sube la *Exigencia* o baja *Máx. candidatos*. Empieza por
los que tienen algo en «Antes de 1960».

**Me sale un río o una carretera como candidato.** Comprueba que están marcadas las
casillas «Ignorar ríos…» e «Ignorar carreteras…». Sin conexión, OpenStreetMap no se puede
consultar y las carreteras no se filtran (el registro lo avisa).

**¿Puedo analizar sin interfaz?**
```bash
uv run lidar-explorer-cli --bbox OESTE SUR ESTE NORTE --name mi_zona
uv run lidar-explorer-cli --bbox ... --dem local_laz --files hojas/*.laz
```
`--help` muestra todas las opciones.

**Un caso real para probar.** El posible campamento romano de **El Barrito** (Jerez de los
Caballeros, Badajoz), descubierto con LiDAR (Paniego Díaz 2021, *Revista Onoba* 9,
[doi:10.33776/onoba.v9i0.5186](http://dx.doi.org/10.33776/onoba.v9i0.5186)): un cuadrado de
~460 m con taludes de 8–10 m de ancho. Zona `-6.8930 38.2370 -6.8720 38.2520`, hojas LAZ
del huso 29 `684-4236 · 685-4236 · 686-4236 · 684-4235 · 685-4235 · 686-4235`. Para verlo:
vista rápida **3** (sombreado + LRM).

---

## 10. Ayuda y contacto

¿Algo no funciona o tienes una duda? Escribe a
**[javierluengogutierrez@gmail.com](mailto:javierluengogutierrez@gmail.com?subject=LiDAR%20Explorer)**.

Para poder ayudarte rápido, incluye:

1. Tu sistema (Windows 10/11, Linux, WSL) y cómo lo abriste (`uv run lidar-explorer`…).
2. Qué estabas haciendo y qué esperabas que pasara.
3. El mensaje de error o el **registro** (el cuadro de texto bajo «Analizar zona» en la
   pestaña *Análisis*): cópialo y pégalo en el correo.
4. Si es sobre un análisis, la zona (aparece en la pestaña *Análisis*) o el fichero
   `proyecto.json` de su carpeta.

---

## Licencia

[GPL-3.0-or-later](LICENSE). Puedes usar, estudiar, modificar y compartir el programa; si
distribuyes una versión modificada, debe seguir siendo libre bajo la misma licencia.

Los datos que descarga (IGN, CNIG, PNOA, OpenStreetMap) tienen sus propias licencias: cita
la fuente cuando publiques resultados.

## Más información

- [Cómo funciona por dentro](docs/metodo.md): fuentes de datos, cálculo del relieve,
  detección, puntuación y estructura del código.
- Tests: `uv run pytest`.
