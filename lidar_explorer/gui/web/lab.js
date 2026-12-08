/* Estudio de relieve: visualización del terreno en vivo (WebGL2).
 *
 * Sombreados, pendiente y mezclas se calculan en la GPU a partir del MDT real, así que
 * cualquier ajuste (luz, exageración vertical, niveles, gamma, fusión…) es instantáneo.
 * Los productos caros (LRM, SVF, aperturas) vienen precalculados de Python (analysis/lab.py).
 * Las fotos aéreas admiten estiramiento por decorrelación (tipo DStretch) en RGB o LAB.
 *
 * Depende de map.html: map, el(), registerLayer(), setVisible(), py().
 */
"use strict";
(function () {

// ------------------------------------------------------------------ catálogo
// Orden de composición: de abajo arriba.
const LAYERS = [
  { id: "photo",   name: "Foto aérea",                    hint: "Ortofoto actual o histórica; admite DStretch" },
  { id: "hypso",   name: "Altura (hipsometría)",          hint: "Color por altitud; «estirar a la vista» para el detalle local" },
  { id: "svf",     name: "Sky-View Factor",               hint: "Oscuro = encajado: fosos, caminos hundidos, hoyos" },
  { id: "openpos", name: "Apertura + (crestas, muros)",   hint: "Claro = convexo: muros, taludes, bordes de terraza" },
  { id: "openneg", name: "Apertura − (zanjas, fosos)",    hint: "Oscuro = cóncavo: zanjas, fosos, vaguadas" },
  { id: "slope",   name: "Pendiente",                     hint: "Oscuro = empinado; marca taludes y bordes" },
  { id: "multihs", name: "Sombreado multidireccional",    hint: "4 luces ponderadas (MDOW): no esconde lo alineado con la luz" },
  { id: "hs",      name: "Sombreado (luz rasante)",       hint: "Una luz: muévela con Q/E, W/S o manteniendo L" },
  { id: "lrm",     name: "Relieve local (LRM)",           hint: "Rojo = sobreelevado, azul = rehundido" },
];
const IDX = Object.fromEntries(LAYERS.map((l, i) => [l.id, i]));
const BLENDS = ["normal", "multiply", "screen", "overlay", "soft-light", "hard-light",
                "darken", "lighten", "difference"];
const BLEND_ES = { normal: "normal", multiply: "multiplicar", screen: "trama", overlay: "superponer",
                   "soft-light": "luz suave", "hard-light": "luz fuerte", darken: "oscurecer",
                   lighten: "aclarar", difference: "diferencia" };
const RAMPS = ["gris", "rojo-azul", "terreno", "magma", "viridis", "incandescente", "sepia"];
const DS_MODES = ["sin DStretch", "DStretch RGB", "DStretch LAB", "DStretch LAB solo color"];

const DEF_LAYER = { on: false, solo: false, op: 1, blend: 0, gamma: 1, lo: 0, hi: 1, inv: false, ramp: 0 };
function defaults() {
  const L = {};
  for (const l of LAYERS) L[l.id] = { ...DEF_LAYER };
  L.hypso.ramp = 2;
  L.lrm.ramp = 1;
  L.slope.inv = true;
  L.openneg.inv = true;
  L.multihs.on = true;
  return {
    layers: L, az: 315, alt: 35, z: 1, bright: 0, contrast: 1, gamma: 1, sat: 1,
    lrmR: null, photo: null, ds: 0, dsScale: 1.5, dsView: false, hyp: null, slopeMax: 35,
  };
}

// Presets: parten de «todo apagado» y encienden/ajustan lo indicado.
const PRESETS = [
  { key: "1", name: "Luz rasante", desc: "Sol bajo y relieve exagerado: como iluminar un panel con linterna",
    set: { az: 315, alt: 18, z: 2, layers: { hs: { on: true, gamma: 1.3 } } } },
  { key: "2", name: "VAT arqueológico", desc: "Composición clásica: SVF + aperturas + pendiente + sombra",
    set: { alt: 35, z: 1.5, layers: {
      svf: { on: true }, openpos: { on: true, blend: 1, op: 0.5 },
      slope: { on: true, blend: 1, op: 0.5 }, hs: { on: true, blend: 3, op: 0.55 } } } },
  { key: "3", name: "Sombreado + LRM (RVT)", desc: "Sombreado multidireccional con el relieve local al 35 %: la vista con la que se han detectado campamentos romanos (p. ej. El Barrito, Paniego 2021)",
    set: { layers: { multihs: { on: true }, lrm: { on: true, blend: 0, op: 0.35 } } } },
  { key: "4", name: "Fosos y caminos hundidos", desc: "SVF + apertura negativa con contraste alto",
    set: { contrast: 1.3, layers: { svf: { on: true, lo: 0.25 }, openneg: { on: true, blend: 1, op: 0.75 } } } },
  { key: "5", name: "Túmulos y muros", desc: "Apertura positiva + LRM fino + sombra suave",
    set: { lrmR: "min", z: 2, layers: { openpos: { on: true }, lrm: { on: true, blend: 1, op: 0.75 },
                                        hs: { on: true, blend: 4, op: 0.5 } } } },
  { key: "6", name: "Altura + sombra", desc: "Hipsometría estirada a la vista bajo sombreado",
    set: { z: 2, hypView: true, layers: { hypso: { on: true }, multihs: { on: true, blend: 1, op: 0.75 } } } },
  { key: "7", name: "Foto 1956 + relieve", desc: "Vuelo americano con el relieve superpuesto",
    set: { photo: "ams1956", alt: 25, z: 3, layers: { photo: { on: true }, hs: { on: true, blend: 3, op: 0.7 } } } },
  { key: "8", name: "DStretch foto", desc: "Decorrelación LAB: realza diferencias de color (marcas de cultivo)",
    set: { ds: 2, dsScale: 2, layers: { photo: { on: true }, multihs: { on: true, blend: 4, op: 0.35 } } } },
  { key: "9", name: "Exageración extrema", desc: "Z×10, sol bajo y pendiente: saca lo casi plano",
    set: { z: 10, alt: 30, layers: { multihs: { on: true, gamma: 1.4 }, slope: { on: true, blend: 1, op: 0.35 } } } },
  { key: "0", name: "Restablecer", desc: "Sombreado multidireccional, sin ajustes", set: {} },
];

// ------------------------------------------------------------------- shader
const VS = `#version 300 es
in vec2 aPos; out vec2 vUv;
void main() { vUv = vec2(aPos.x * 0.5 + 0.5, 0.5 - aPos.y * 0.5); gl_Position = vec4(aPos, 0.0, 1.0); }`;

const FS = `#version 300 es
precision highp float; precision highp int;
in vec2 vUv; out vec4 outColor;
uniform sampler2D uDem, uLrm, uSvf, uOpos, uOneg, uPhoto;
uniform ivec2 uSize;
uniform vec2 uDemR, uLrmR, uSvfR, uOposR, uOnegR;
uniform float uCell, uZ, uAz, uAlt;
uniform float uOn[9], uOp[9], uGam[9], uLo[9], uHi[9], uInv[9];
uniform int uBlend[9], uRamp[9];
uniform vec2 uNorm[9];
uniform float uBright, uContrast, uGamma, uSat;
uniform int uDsMode; uniform vec3 uDsMean; uniform mat3 uDsMat;

vec2 fv(sampler2D t, ivec2 p) {
  p = clamp(p, ivec2(0), uSize - 1);
  vec4 c = texelFetch(t, p, 0);
  return vec2((c.r * 65280.0 + c.g * 255.0) / 65535.0, c.b);
}
vec2 bil(sampler2D t, vec2 px) {
  vec2 q = px - 0.5; vec2 i = floor(q); vec2 f = q - i; ivec2 ii = ivec2(i);
  return mix(mix(fv(t, ii), fv(t, ii + ivec2(1, 0)), f.x),
             mix(fv(t, ii + ivec2(0, 1)), fv(t, ii + ivec2(1, 1)), f.x), f.y);
}
float val(sampler2D t, vec2 px, vec2 r) { return r.x + bil(t, px).x * (r.y - r.x); }

vec3 lerp3(vec3 a, vec3 b, float t) { return mix(a, b, clamp(t, 0.0, 1.0)); }
vec3 ramp5(float t, vec3 a, vec3 b, vec3 c, vec3 d, vec3 e) {
  t = clamp(t, 0.0, 1.0) * 4.0;
  if (t < 1.0) return lerp3(a, b, t); if (t < 2.0) return lerp3(b, c, t - 1.0);
  if (t < 3.0) return lerp3(c, d, t - 2.0); return lerp3(d, e, t - 3.0);
}
vec3 ramp(int r, float t) {
  if (r == 1) return t < 0.5 ? lerp3(vec3(33,102,172)/255.0, vec3(247)/255.0, t * 2.0)
                             : lerp3(vec3(247)/255.0, vec3(178,24,43)/255.0, t * 2.0 - 1.0);
  if (r == 2) return ramp5(t, vec3(40,90,60)/255.0, vec3(120,170,90)/255.0, vec3(230,215,140)/255.0,
                           vec3(160,110,70)/255.0, vec3(250)/255.0);
  if (r == 3) return ramp5(t, vec3(0,0,4)/255.0, vec3(80,18,123)/255.0, vec3(183,55,121)/255.0,
                           vec3(252,137,97)/255.0, vec3(252,253,191)/255.0);
  if (r == 4) return ramp5(t, vec3(68,1,84)/255.0, vec3(59,82,139)/255.0, vec3(33,145,140)/255.0,
                           vec3(94,201,98)/255.0, vec3(253,231,37)/255.0);
  if (r == 5) return ramp5(t, vec3(0), vec3(110,10,0)/255.0, vec3(200,40,0)/255.0,
                           vec3(255,170,0)/255.0, vec3(255,255,220)/255.0);
  if (r == 6) return lerp3(vec3(35,22,12)/255.0, vec3(250,236,205)/255.0, t);
  return vec3(t);
}
float levels(int i, float t) {
  t = clamp((t - uLo[i]) / max(uHi[i] - uLo[i], 1e-4), 0.0, 1.0);
  if (uInv[i] > 0.5) t = 1.0 - t;
  return pow(t, 1.0 / uGam[i]);
}
float norm(int i, float v) { return (v - uNorm[i].x) / max(uNorm[i].y - uNorm[i].x, 1e-9); }

float softD(float b) { return b <= 0.25 ? ((16.0 * b - 12.0) * b + 4.0) * b : sqrt(b); }
float soft1(float b, float s) { return s <= 0.5 ? b - (1.0 - 2.0 * s) * b * (1.0 - b)
                                                : b + (2.0 * s - 1.0) * (softD(b) - b); }
vec3 blend(int m, vec3 b, vec3 s) {
  if (m == 1) return b * s;
  if (m == 2) return 1.0 - (1.0 - b) * (1.0 - s);
  if (m == 3) return mix(2.0 * b * s, 1.0 - 2.0 * (1.0 - b) * (1.0 - s), step(0.5, b));
  if (m == 4) return vec3(soft1(b.r, s.r), soft1(b.g, s.g), soft1(b.b, s.b));
  if (m == 5) return mix(2.0 * b * s, 1.0 - 2.0 * (1.0 - b) * (1.0 - s), step(0.5, s));
  if (m == 6) return min(b, s);
  if (m == 7) return max(b, s);
  if (m == 8) return abs(b - s);
  return s;
}

// sRGB <-> CIELAB (D65)
vec3 toLin(vec3 c) { return mix(c / 12.92, pow((c + 0.055) / 1.055, vec3(2.4)), step(0.04045, c)); }
vec3 toSrgb(vec3 c) { c = max(c, 0.0); return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(0.0031308, c)); }
float fl(float t) { return t > 0.008856 ? pow(t, 1.0 / 3.0) : 7.787 * t + 16.0 / 116.0; }
float fli(float t) { return t > 0.206893 ? t * t * t : (t - 16.0 / 116.0) / 7.787; }
vec3 rgb2lab(vec3 c) {
  vec3 l = toLin(c);
  vec3 xyz = mat3(0.4124, 0.2126, 0.0193, 0.3576, 0.7152, 0.1192, 0.1805, 0.0722, 0.9505) * l;
  xyz /= vec3(0.95047, 1.0, 1.08883);
  vec3 f = vec3(fl(xyz.x), fl(xyz.y), fl(xyz.z));
  return vec3(116.0 * f.y - 16.0, 500.0 * (f.x - f.y), 200.0 * (f.y - f.z));
}
vec3 lab2rgb(vec3 lab) {
  float fy = (lab.x + 16.0) / 116.0; float fx = fy + lab.y / 500.0; float fz = fy - lab.z / 200.0;
  vec3 xyz = vec3(fli(fx), fli(fy), fli(fz)) * vec3(0.95047, 1.0, 1.08883);
  vec3 l = mat3(3.2406, -0.9689, 0.0557, -1.5372, 1.8758, -0.2040, -0.4986, 0.0415, 1.0570) * xyz;
  return clamp(toSrgb(l), 0.0, 1.0);
}

void main() {
  vec2 px = vUv * vec2(uSize);
  vec2 d0 = bil(uDem, px);
  if (d0.y < 0.99) { outColor = vec4(0.0); return; }
  float h = uDemR.x + d0.x * (uDemR.y - uDemR.x);
  float hl = val(uDem, px - vec2(1, 0), uDemR), hr = val(uDem, px + vec2(1, 0), uDemR);
  float hn = val(uDem, px - vec2(0, 1), uDemR), hs = val(uDem, px + vec2(0, 1), uDemR);
  float dzdx = (hr - hl) / (2.0 * uCell) * uZ;
  float dzdy = (hn - hs) / (2.0 * uCell) * uZ;
  float slp = atan(length(vec2(dzdx, dzdy)));
  float asp = atan(-dzdx, -dzdy);
  float sA = sin(uAlt), cA = cos(uAlt), cS = cos(slp), sS = sin(slp);

  vec3 col = vec3(1.0);
  for (int i = 0; i < 9; i++) {
    if (uOn[i] < 0.5) continue;
    vec3 c;
    if (i == 0) {
      vec4 p = texture(uPhoto, vUv);
      if (p.a < 0.5) continue;
      vec3 rgb = p.rgb;
      if (uDsMode == 1) rgb = clamp(uDsMat * (rgb - uDsMean) + uDsMean, 0.0, 1.0);
      else if (uDsMode >= 2) rgb = lab2rgb(uDsMat * (rgb2lab(rgb) - uDsMean) + uDsMean);
      if (uRamp[0] == 0) c = vec3(levels(0, rgb.r), levels(0, rgb.g), levels(0, rgb.b));
      else c = ramp(uRamp[0], levels(0, dot(rgb, vec3(0.299, 0.587, 0.114))));
    } else {
      float v;
      if (i == 1) v = norm(1, h);
      else if (i == 2) v = norm(2, val(uSvf, px, uSvfR));
      else if (i == 3) v = norm(3, val(uOpos, px, uOposR));
      else if (i == 4) v = norm(4, val(uOneg, px, uOnegR));
      else if (i == 5) v = norm(5, degrees(slp));
      else if (i == 6) {
        // MDOW (Mark 1992): 4 luces alrededor del azimut, cada una pesa según
        // lo perpendicular que sea a la orientación de la ladera; no se cancelan.
        float acc = 0.0, wsum = 0.0;
        for (int k = 0; k < 4; k++) {
          float az = uAz + (float(k) - 1.5) * 0.785398;
          float w = pow(sin(asp - az), 2.0) + 1e-3;
          acc += w * clamp(sA * cS + cA * sS * cos(az - asp), 0.0, 1.0);
          wsum += w;
        }
        v = acc / wsum;
      }
      else if (i == 7) v = clamp(sA * cS + cA * sS * cos(uAz - asp), 0.0, 1.0);
      else v = norm(8, val(uLrm, px, uLrmR));
      c = ramp(uRamp[i], levels(i, v));
    }
    col = mix(col, blend(uBlend[i], col, c), uOp[i]);
  }
  col = (col - 0.5) * uContrast + 0.5 + uBright;
  float y = dot(col, vec3(0.299, 0.587, 0.114));
  col = mix(vec3(y), col, uSat);
  col = pow(clamp(col, 0.0, 1.0), vec3(1.0 / uGamma));
  outColor = vec4(col, 1.0);
}`;

// --------------------------------------------------------------- utilidades
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const deep = (o) => JSON.parse(JSON.stringify(o));
function loadImage(url) {
  return new Promise((res, rej) => {
    const im = new Image();
    if (/^https?:/.test(url)) im.crossOrigin = "anonymous";
    im.onload = () => res(im);
    im.onerror = () => rej(new Error("No se pudo cargar " + url));
    im.src = url;
  });
}
function srgbLin(c) { return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }
function fl(t) { return t > 0.008856 ? Math.cbrt(t) : 7.787 * t + 16 / 116; }
function rgb2lab(r, g, b) {
  r = srgbLin(r); g = srgbLin(g); b = srgbLin(b);
  const x = (0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047;
  const y = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  const z = (0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883;
  const fx = fl(x), fy = fl(y), fz = fl(z);
  return [116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)];
}
// Autovalores/vectores de matriz simétrica 3x3 (Jacobi).
function eigSym3(A) {
  const a = A.map((r) => r.slice());
  const V = [[1, 0, 0], [0, 1, 0], [0, 0, 1]];
  for (let it = 0; it < 50; it++) {
    let p = 0, q = 1, m = Math.abs(a[0][1]);
    if (Math.abs(a[0][2]) > m) { p = 0; q = 2; m = Math.abs(a[0][2]); }
    if (Math.abs(a[1][2]) > m) { p = 1; q = 2; m = Math.abs(a[1][2]); }
    if (m < 1e-12) break;
    const th = 0.5 * Math.atan2(2 * a[p][q], a[q][q] - a[p][p]);
    const c = Math.cos(th), s = Math.sin(th);
    for (let k = 0; k < 3; k++) {
      const akp = a[k][p], akq = a[k][q];
      a[k][p] = c * akp - s * akq; a[k][q] = s * akp + c * akq;
    }
    for (let k = 0; k < 3; k++) {
      const apk = a[p][k], aqk = a[q][k];
      a[p][k] = c * apk - s * aqk; a[q][k] = s * apk + c * aqk;
    }
    for (let k = 0; k < 3; k++) {
      const vkp = V[k][p], vkq = V[k][q];
      V[k][p] = c * vkp - s * vkq; V[k][q] = s * vkp + c * vkq;
    }
  }
  return { values: [a[0][0], a[1][1], a[2][2]], vectors: V };
}
window.__labTest = { eigSym3, rgb2lab };

// ------------------------------------------------------------------ estudio
class Lab {
  constructor(meta, key, group) {
    this.meta = meta; this.key = key; this.group = group;
    this.st = defaults();
    this.selected = "multihs";
    this.texs = {}; this.photoImgs = {}; this.demCPU = null; this.dsCache = {};
    this.pending = false; this.spin = false; this.lamp = false;
  }

  url(f) { return this.meta.base + f; }

  async init() {
    const m = this.meta;
    const maxT = 4096;
    const up = clamp(Math.floor(2048 / Math.max(m.width, m.height)), 1, 4);
    let cw = m.width * up, ch = m.height * up;
    const ph = m.photos[0];
    if (ph && ph.width > cw) { cw = ph.width; ch = Math.round(ph.width * m.height / m.width); }
    const k = Math.min(1, maxT / Math.max(cw, ch));
    cw = Math.round(cw * k); ch = Math.round(ch * k);
    const canvas = this.canvas = document.createElement("canvas");
    canvas.width = cw; canvas.height = ch;
    const gl = this.gl = canvas.getContext("webgl2", { premultipliedAlpha: true, preserveDrawingBuffer: true,
                                                       antialias: false });
    if (!gl) throw new Error("WebGL2 no disponible en este equipo");
    this.prog = this._program(VS, FS);
    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 1, -1, -1, 1, 1, 1]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(this.prog, "aPos");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    gl.pixelStorei(gl.UNPACK_COLORSPACE_CONVERSION_WEBGL, gl.NONE);
    gl.pixelStorei(gl.UNPACK_PREMULTIPLY_ALPHA_WEBGL, false);

    const L = m.layers;
    const demImg = await loadImage(this.url(L.dem.file));
    this.texs.dem = this._tex(demImg, false);
    this.demImg = demImg;
    for (const id of ["svf", "openpos", "openneg"]) {
      if (L[id]) this.texs[id] = this._tex(await loadImage(this.url(L[id].file)), false);
    }
    this.texs.empty = this._tex(null, false);
    this.st.lrmR = this._pickLrm(15);
    await this._loadLrm(this.st.lrmR);
    if (m.photos.length) await this._setPhoto(m.photos[0].id);
    this.st.photo = m.photos.length ? m.photos[0].id : null;
    this.base = deep(this.st);

    // capa Leaflet
    const CanvasOverlay = L_CanvasOverlay();
    this.layer = new CanvasOverlay(canvas, m.bounds, { pane: "p_" + this.key + "_lab", interactive: false });
    this.rec = registerLayer(this.key + "_lab", "★ Estudio de relieve (en vivo)", this.group, this.layer,
                             { visible: true, z: 640, bounds: m.bounds, removable: true });
    this._buildPanel();
    if (IN_QT) py("labReady", JSON.stringify(labInfo(this)));
    // vista inicial: VAT, la que más se lee de un vistazo (el sombreado solo queda plano en llano)
    await this.applyPreset(PRESETS.find((p) => p.key === "2"));
  }

  _program(vs, fs) {
    const gl = this.gl;
    const mk = (type, src) => {
      const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      return s;
    };
    const p = gl.createProgram();
    gl.attachShader(p, mk(gl.VERTEX_SHADER, vs)); gl.attachShader(p, mk(gl.FRAGMENT_SHADER, fs));
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    return p;
  }
  _tex(img, linear) {
    const gl = this.gl, t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    const f = linear ? gl.LINEAR : gl.NEAREST;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, f);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, f);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    if (img) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, gl.RGBA, gl.UNSIGNED_BYTE, img);
    else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, 1, 1, 0, gl.RGBA, gl.UNSIGNED_BYTE, new Uint8Array(4));
    return t;
  }
  _pickLrm(r) {
    const radii = this.meta.lrm_radii;
    if (!radii.length) return null;
    if (r === "min") return radii[0];
    return radii.reduce((a, b) => (Math.abs(b - r) < Math.abs(a - r) ? b : a));
  }
  async _loadLrm(r) {
    if (r == null) return;
    const id = "lrm" + r;
    if (!this.texs[id]) this.texs[id] = this._tex(await loadImage(this.url(this.meta.layers[id].file)), false);
  }
  async _setPhoto(pid) {
    if (!pid) return;
    if (!this.photoImgs[pid]) {
      const p = this.meta.photos.find((x) => x.id === pid);
      if (!p) return;
      const img = await loadImage(this.url(p.file));
      this.photoImgs[pid] = img;
      this.texs["photo_" + pid] = this._tex(img, true);
    }
  }

  // ------------------------------------------------------------ estadísticas
  _viewFrac() {
    // rectángulo de la vista en coordenadas 0..1 de la imagen (Mercator lineal en y)
    const b = map.getBounds(), [[s, w], [n, e]] = this.meta.bounds;
    const my = (lat) => Math.log(Math.tan(Math.PI / 4 + lat * Math.PI / 360));
    const x0 = clamp((b.getWest() - w) / (e - w), 0, 1), x1 = clamp((b.getEast() - w) / (e - w), 0, 1);
    const y0 = clamp((my(n) - my(b.getNorth())) / (my(n) - my(s)), 0, 1);
    const y1 = clamp((my(n) - my(b.getSouth())) / (my(n) - my(s)), 0, 1);
    return (x1 - x0 < 0.01 || y1 - y0 < 0.01) ? [0, 0, 1, 1] : [x0, y0, x1, y1];
  }
  _pixels(img, maxSide = 700) {
    const k = Math.min(1, maxSide / Math.max(img.width, img.height));
    const c = document.createElement("canvas");
    c.width = Math.max(1, Math.round(img.width * k)); c.height = Math.max(1, Math.round(img.height * k));
    const ctx = c.getContext("2d", { willReadFrequently: true, colorSpace: "srgb" });
    ctx.imageSmoothingEnabled = k < 1;
    ctx.drawImage(img, 0, 0, c.width, c.height);
    return { data: ctx.getImageData(0, 0, c.width, c.height).data, w: c.width, h: c.height };
  }
  stretchHypsoToView() {
    if (!this.demCPU) this.demCPU = this._pixels(this.demImg, 1200);
    const { data, w, h } = this.demCPU, [x0, y0, x1, y1] = this._viewFrac();
    const { lo, hi } = this.meta.layers.dem, vals = [];
    const step = Math.max(1, Math.floor(Math.sqrt(((x1 - x0) * w * (y1 - y0) * h) / 60000)));
    for (let y = Math.floor(y0 * h); y < Math.ceil(y1 * h); y += step)
      for (let x = Math.floor(x0 * w); x < Math.ceil(x1 * w); x += step) {
        const i = (y * w + x) * 4;
        if (data[i + 2] < 128) continue;
        vals.push(lo + ((data[i] * 256 + data[i + 1]) / 65535) * (hi - lo));
      }
    if (vals.length < 10) return;
    vals.sort((a, b) => a - b);
    this.st.hyp = [vals[Math.floor(vals.length * 0.01)], vals[Math.floor(vals.length * 0.99)]];
    if (this.st.hyp[1] - this.st.hyp[0] < 0.2) this.st.hyp[1] = this.st.hyp[0] + 0.2;
    this.changed();
  }
  _dstretch() {
    const st = this.st, img = this.photoImgs[st.photo];
    if (!st.ds || !img) return null;
    const ck = [st.photo, st.ds, st.dsScale, st.dsView ? this._viewFrac().map((v) => v.toFixed(3)).join() : "all"].join("|");
    if (this.dsCache.key === ck) return this.dsCache.val;
    if (!this.photoCPU || this.photoCPU.id !== st.photo) this.photoCPU = { id: st.photo, ...this._pixels(img) };
    const { data, w, h } = this.photoCPU;
    const [x0, y0, x1, y1] = st.dsView ? this._viewFrac() : [0, 0, 1, 1];
    const lab = st.ds >= 2;
    const mean = [0, 0, 0], C = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    let n = 0;
    const samples = [];
    for (let y = Math.floor(y0 * h); y < Math.ceil(y1 * h); y++)
      for (let x = Math.floor(x0 * w); x < Math.ceil(x1 * w); x++) {
        const i = (y * w + x) * 4;
        if (data[i + 3] < 128) continue;
        const r = data[i] / 255, g = data[i + 1] / 255, b = data[i + 2] / 255;
        const v = lab ? rgb2lab(r, g, b) : [r, g, b];
        samples.push(v); mean[0] += v[0]; mean[1] += v[1]; mean[2] += v[2]; n++;
      }
    if (n < 50) return null;
    mean.forEach((_, k) => (mean[k] /= n));
    for (const v of samples)
      for (let a = 0; a < 3; a++) for (let b = 0; b < 3; b++) C[a][b] += (v[a] - mean[a]) * (v[b] - mean[b]);
    for (let a = 0; a < 3; a++) for (let b = 0; b < 3; b++) C[a][b] /= n;
    let T;
    if (st.ds === 3) {
      // solo crominancia (a, b); L se conserva
      const C2 = [[1, 0, 0], [0, C[1][1], C[1][2]], [0, C[2][1], C[2][2]]];
      T = this._whiten(C2, [1, 2]);
      T[0] = [1, 0, 0]; T[1][0] = T[2][0] = 0;
    } else T = this._whiten(C, [0, 1, 2]);
    // mat3 de GLSL: columnas
    const colMajor = [T[0][0], T[1][0], T[2][0], T[0][1], T[1][1], T[2][1], T[0][2], T[1][2], T[2][2]];
    const val = { mean, mat: colMajor };
    this.dsCache = { key: ck, val };
    return val;
  }
  _whiten(C, idx) {
    const { values, vectors: V } = eigSym3(C);
    const lam = values.map((l) => Math.max(l, 1e-9));
    const target = this.st.dsScale * Math.sqrt(idx.reduce((s, k) => s + lam[k], 0) / idx.length);
    const T = [[0, 0, 0], [0, 0, 0], [0, 0, 0]];
    for (let a = 0; a < 3; a++) for (let b = 0; b < 3; b++) {
      let s = 0;
      for (let k = 0; k < 3; k++) s += V[a][k] * (target / Math.sqrt(lam[k])) * V[b][k];
      T[a][b] = s;
    }
    return T;
  }

  // ------------------------------------------------------------------ render
  changed() {
    if (this.pending) return;
    this.pending = true;
    requestAnimationFrame(() => { this.pending = false; this.render(); this.syncUI(); });
  }
  effective() {
    // capas activas teniendo en cuenta «solo»: una sola capa en solo se ve pura (normal, 100 %)
    const L = this.st.layers, solos = LAYERS.filter((l) => L[l.id].solo).map((l) => l.id);
    const out = {};
    for (const l of LAYERS) {
      const s = L[l.id];
      if (solos.length === 1) out[l.id] = s.solo ? { ...s, on: true, op: 1, blend: 0 } : { ...s, on: false };
      else if (solos.length > 1) out[l.id] = { ...s, on: s.solo };
      else out[l.id] = s;
    }
    if (!this.st.photo) out.photo = { ...out.photo, on: false };
    if (this.st.lrmR == null) out.lrm = { ...out.lrm, on: false };
    for (const id of ["svf", "openpos", "openneg"]) if (!this.texs[id]) out[id] = { ...out[id], on: false };
    return { layers: out, solos };
  }
  render() {
    const gl = this.gl, p = this.prog, st = this.st, m = this.meta, Ls = m.layers;
    gl.viewport(0, 0, this.canvas.width, this.canvas.height);
    gl.useProgram(p);
    const u = (n) => gl.getUniformLocation(p, n);
    const lrmId = st.lrmR != null ? "lrm" + st.lrmR : null;
    const texList = [["uDem", "dem"], ["uLrm", lrmId], ["uSvf", "svf"], ["uOpos", "openpos"],
                     ["uOneg", "openneg"], ["uPhoto", st.photo ? "photo_" + st.photo : null]];
    texList.forEach(([name, id], i) => {
      gl.activeTexture(gl.TEXTURE0 + i);
      gl.bindTexture(gl.TEXTURE_2D, (id && this.texs[id]) || this.texs.empty);
      gl.uniform1i(u(name), i);
    });
    gl.uniform2i(u("uSize"), m.width, m.height);
    const rng = (id) => (id && Ls[id] ? [Ls[id].lo, Ls[id].hi] : [0, 1]);
    gl.uniform2fv(u("uDemR"), rng("dem"));
    gl.uniform2fv(u("uLrmR"), rng(lrmId));
    gl.uniform2fv(u("uSvfR"), rng("svf"));
    gl.uniform2fv(u("uOposR"), rng("openpos"));
    gl.uniform2fv(u("uOnegR"), rng("openneg"));
    gl.uniform1f(u("uCell"), m.cell_m);
    gl.uniform1f(u("uZ"), st.z);
    gl.uniform1f(u("uAz"), (st.az * Math.PI) / 180);
    gl.uniform1f(u("uAlt"), (st.alt * Math.PI) / 180);
    const { layers: E } = this.effective();
    const pct = (id) => (Ls[id] ? [Ls[id].p2, Ls[id].p98] : [0, 1]);
    const hyp = st.hyp || pct("dem");
    const a98 = lrmId ? Ls[lrmId].a98 : 1, med = lrmId ? Ls[lrmId].p50 : 0;
    const norms = { photo: [0, 1], hypso: hyp, svf: pct("svf"), openpos: pct("openpos"), openneg: pct("openneg"),
                    slope: [0, st.slopeMax], multihs: [0, 1], hs: [0, 1], lrm: [med - a98, med + a98] };
    const arr = (f) => LAYERS.map((l) => f(E[l.id], l.id));
    gl.uniform1fv(u("uOn"), arr((s) => (s.on ? 1 : 0)));
    gl.uniform1fv(u("uOp"), arr((s) => s.op));
    gl.uniform1fv(u("uGam"), arr((s) => s.gamma));
    gl.uniform1fv(u("uLo"), arr((s) => s.lo));
    gl.uniform1fv(u("uHi"), arr((s) => s.hi));
    gl.uniform1fv(u("uInv"), arr((s) => (s.inv ? 1 : 0)));
    gl.uniform1iv(u("uBlend"), arr((s) => s.blend));
    gl.uniform1iv(u("uRamp"), arr((s) => s.ramp));
    gl.uniform2fv(u("uNorm"), LAYERS.flatMap((l) => norms[l.id]));
    gl.uniform1f(u("uBright"), st.bright);
    gl.uniform1f(u("uContrast"), st.contrast);
    gl.uniform1f(u("uGamma"), st.gamma);
    gl.uniform1f(u("uSat"), st.sat);
    const ds = E.photo.on ? this._dstretch() : null;
    gl.uniform1i(u("uDsMode"), ds ? st.ds : 0);
    gl.uniform3fv(u("uDsMean"), ds ? ds.mean : [0, 0, 0]);
    gl.uniformMatrix3fv(u("uDsMat"), false, ds ? ds.mat : [1, 0, 0, 0, 1, 0, 0, 0, 1]);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
  }

  // ----------------------------------------------------------------- acciones
  async applyPreset(pr) {
    const keep = { photo: this.st.photo, lrmR: this.st.lrmR, hyp: null };
    const st = deep(this.base);
    for (const l of LAYERS) st.layers[l.id] = { ...DEF_LAYER, ramp: this.base.layers[l.id].ramp,
                                                inv: this.base.layers[l.id].inv };
    const set = deep(pr.set || {});
    if (!Object.keys(set).length) st.layers.multihs.on = true;
    for (const [k, v] of Object.entries(set)) {
      if (k === "layers") for (const [id, o] of Object.entries(v)) Object.assign(st.layers[id], o);
      else if (k !== "hypView") st[k] = v;
    }
    st.photo = set.photo && this.meta.photos.some((p) => p.id === set.photo) ? set.photo : keep.photo;
    st.lrmR = set.lrmR != null ? this._pickLrm(set.lrmR) : keep.lrmR;
    this.st = st;
    this.dsCache = {};
    await this._setPhoto(st.photo);
    await this._loadLrm(st.lrmR);
    if (set.hypView) this.stretchHypsoToView();
    this.toast(pr.name);
    this.changed();
  }
  solo(id, additive) {
    const L = this.st.layers;
    if (additive) L[id].solo = !L[id].solo;
    else {
      const only = L[id].solo && LAYERS.filter((l) => L[l.id].solo).length === 1;
      for (const l of LAYERS) L[l.id].solo = false;
      L[id].solo = !only;
    }
    this.selected = id;
    this.changed();
  }
  mix() { for (const l of LAYERS) this.st.layers[l.id].solo = false; this.changed(); }
  exportImage() {
    this.render();
    const name = `${this.meta.name || "zona"}_az${Math.round(this.st.az)}_alt${Math.round(this.st.alt)}_z${this.st.z.toFixed(1)}`;
    const url = this.canvas.toDataURL("image/png");
    if (typeof qt !== "undefined") { py("saveImage", name, url); this.toast("Exportando imagen georreferenciada…"); }
    else { const a = el("a", { href: url, download: name + ".png" }); a.click(); }
  }
  toast(msg) {
    const t = document.getElementById("labToast");
    t.textContent = msg; t.classList.add("show");
    clearTimeout(this._tt); this._tt = setTimeout(() => t.classList.remove("show"), 1400);
  }
  setSpin(on) {
    this.spin = on;
    const tick = (t0) => (t) => {
      if (!this.spin) return;
      this.st.az = (this.st.az + ((t - t0) / 1000) * 40) % 360;
      this.changed();
      requestAnimationFrame(tick(t));
    };
    if (on) requestAnimationFrame((t) => requestAnimationFrame(tick(t)));
    this.changed();
  }

  // --------------------------------------------------------------------- UI
  _buildPanel() {
    const P = document.getElementById("lab");
    P.innerHTML = "";
    P.style.display = "block";
    this.binds = [];
    const st = () => this.st;
    const bind = (elm, get, set, ev = "input") => {
      this.binds.push(() => { const v = get(); if (elm.type === "checkbox") elm.checked = !!v; else elm.value = v; });
      elm.addEventListener(ev, () => { set(elm.type === "checkbox" ? elm.checked : elm.value); this.changed(); });
      return elm;
    };
    const slider = (label, min, max, step, get, set, fmt, title = "") => {
      const r = el("input", { type: "range", min, max, step });
      const out = el("span", { class: "val" });
      this.binds.push(() => { out.textContent = fmt(); });
      bind(r, get, (v) => set(+v));
      r.addEventListener("dblclick", () => { const b = this.base; set(null, b); this.changed(); });
      return el("div", { class: "lrow", title }, el("span", { class: "lbl" }, label), r, out);
    };
    // exponenciales: posición de slider <-> valor
    const zPos = (z) => ((Math.log2(z) + 1) / 6) * 100, zVal = (p) => Math.pow(2, (p / 100) * 6 - 1);
    const gPos = (g) => Math.log2(g) * 50, gVal = (p) => Math.pow(2, p / 50);

    const head = el("div", { class: "lhead" },
      el("b", {}, "Estudio de relieve"),
      el("span", {},
        el("button", { title: "Exportar PNG georreferenciado (P)", onclick: () => this.exportImage() }, "💾"),
        el("button", { title: "Atajos de teclado (?)", onclick: () => toggleHelp() }, "?"),
        el("button", { title: "Plegar (F oculta todos los paneles)", onclick: () => P.classList.toggle("collapsed") }, "–")));
    const mode = el("div", { class: "mode" });
    this.binds.push(() => {
      const { solos } = this.effective();
      mode.innerHTML = "";
      if (solos.length) {
        mode.append(el("span", { class: "solo" }, "SOLO: " + solos.map((id) => LAYERS[IDX[id]].name).join(" + ")),
                    el("button", { onclick: () => this.mix() }, "Ver mezcla (M / Espacio)"));
      } else mode.append(el("span", {}, "Viendo la MEZCLA de capas activas"));
    });

    // presets
    const pre = el("div", { class: "presets" });
    for (const pr of PRESETS)
      pre.append(el("button", { title: pr.desc + " (tecla " + pr.key + ")", onclick: () => this.applyPreset(pr) },
                    el("kbd", {}, pr.key), " " + pr.name));
    const custom = el("div", { class: "presets custom" });
    const drawCustom = () => {
      custom.innerHTML = "";
      for (const [i, pr] of loadCustom().entries()) {
        const b = el("button", { title: "Preset guardado", onclick: () => this.applyPreset(pr) }, "★ " + pr.name);
        const x = el("span", { class: "del", title: "Borrar", onclick: (e) => { e.stopPropagation();
          const all = loadCustom(); all.splice(i, 1); saveCustom(all); drawCustom(); } }, "×");
        b.append(x); custom.append(b);
      }
      custom.append(el("button", { title: "Guarda el ajuste actual como preset", onclick: () => {
        const name = prompt("Nombre del preset:"); if (!name) return;
        const s = deep(this.st); delete s.hyp;
        for (const l of LAYERS) s.layers[l.id].solo = false;
        const all = loadCustom(); all.push({ name, set: s }); saveCustom(all); drawCustom();
      } }, "+ Guardar ajuste"));
    };
    drawCustom();

    // luz y relieve
    const light = el("div", { class: "sect" },
      slider("Azimut luz", 0, 360, 1, () => st().az, (v, b) => (st().az = b ? b.az : v),
             () => Math.round(st().az) + "°", "Dirección de la luz (Q/E). Doble clic: restablecer"),
      slider("Altura sol", 1, 90, 1, () => st().alt, (v, b) => (st().alt = b ? b.alt : v),
             () => Math.round(st().alt) + "°", "Bajo = luz rasante, sombras largas (W/S)"),
      slider("Exager. Z", 0, 100, 0.5, () => zPos(st().z), (v, b) => (st().z = b ? b.z : zVal(v)),
             () => "×" + st().z.toFixed(st().z < 10 ? 1 : 0), "Multiplica las alturas (Z/X)"),
      el("div", { class: "lrow btns" },
        bind(el("input", { type: "checkbox" }), () => this.spin, (v) => this.setSpin(v), "change"),
        el("span", {}, "girar luz (R)"),
        el("span", { class: "hint" }, "Mantén L y mueve el ratón: linterna")));
    const glob = el("div", { class: "sect" },
      slider("Brillo", -50, 50, 1, () => st().bright * 100, (v, b) => (st().bright = b ? 0 : v / 100),
             () => Math.round(st().bright * 100), "B/N"),
      slider("Contraste", 0, 100, 1, () => gPos(st().contrast) + 50, (v, b) => (st().contrast = b ? 1 : gVal(v - 50)),
             () => st().contrast.toFixed(2), "[ / ]"),
      slider("Gamma", -100, 100, 1, () => gPos(st().gamma), (v, b) => (st().gamma = b ? 1 : gVal(v)),
             () => st().gamma.toFixed(2), "G/H: subir gamma aclara sombras"),
      slider("Saturación", 0, 300, 1, () => st().sat * 100, (v, b) => (st().sat = b ? 1 : v / 100),
             () => Math.round(st().sat * 100) + "%", "Color de foto y paletas"));

    // mezclador
    const mixer = el("div", { class: "mixer" });
    for (const l of LAYERS) mixer.append(this._layerRow(l, bind, slider, gPos, gVal));

    const sec = (title, body, open = true) => {
      const h = el("h4", {}, title);
      if (!open) h.classList.add("closed");
      h.onclick = () => h.classList.toggle("closed");
      return [h, body];
    };
    P.append(head, mode, ...sec("Presets", el("div", {}, pre, custom)), ...sec("Luz y relieve", light),
             ...sec("Capas (abajo → arriba)", mixer), ...sec("Ajuste global", glob, false),
             el("div", { class: "foot" }, `${this.meta.width}×${this.meta.height} px · ${this.meta.res_m} m/px MDT · `
                + `${this.meta.photos.length} fotos`));
    this.syncUI();
  }
  _layerRow(l, bind, slider, gPos, gVal) {
    const s = () => this.st.layers[l.id];
    const row = el("div", { class: "lay", "data-id": l.id, title: l.hint });
    const eye = bind(el("input", { type: "checkbox", title: "Visible en la mezcla (V)" }), () => s().on,
                     (v) => { s().on = v; }, "change");
    const solo = el("button", { class: "solob", title: "Ver sola (Espacio). Ctrl+clic: añadir otra capa al solo" }, "S");
    solo.onclick = (e) => this.solo(l.id, e.ctrlKey || e.metaKey);
    const name = el("span", { class: "nm" }, l.name);
    name.onclick = () => { this.selected = l.id; this.changed(); };
    name.ondblclick = () => this.solo(l.id, false);
    const op = el("input", { type: "range", min: 0, max: 100, title: "Opacidad" });
    bind(op, () => Math.round(s().op * 100), (v) => { s().op = v / 100; s().on = true; });
    const gear = el("span", { class: "gear", title: "Ajuste fino" }, "⚙");
    gear.onclick = () => row.classList.toggle("open");
    const blend = el("select", { title: "Modo de fusión con lo que hay debajo" });
    BLENDS.forEach((b, i) => blend.append(el("option", { value: i }, BLEND_ES[b])));
    bind(blend, () => s().blend, (v) => { s().blend = +v; }, "change");
    const rampSel = el("select", { title: "Paleta" });
    const ramps = l.id === "photo"
      ? [[0, "color natural"], ...RAMPS.slice(1).map((n, i) => [i + 1, n]), [7, "gris (luminancia)"]]
      : RAMPS.map((n, i) => [i, n]);
    ramps.forEach(([i, n]) => rampSel.append(el("option", { value: i }, n)));
    bind(rampSel, () => s().ramp, (v) => { s().ramp = +v; }, "change");
    const inv = bind(el("input", { type: "checkbox", title: "Invertir" }), () => s().inv, (v) => { s().inv = v; }, "change");
    const tools = el("div", { class: "tools" },
      el("div", { class: "lrow" }, el("span", { class: "lbl" }, "Fusión"), blend),
      el("div", { class: "lrow" }, el("span", { class: "lbl" }, "Paleta"), rampSel, inv, el("span", {}, "inv.")),
      slider("Gamma", -100, 100, 1, () => gPos(s().gamma), (v, b) => (s().gamma = b ? 1 : gVal(v)),
             () => s().gamma.toFixed(2)),
      slider("Negro", 0, 100, 1, () => s().lo * 100, (v, b) => (s().lo = b ? 0 : Math.min(v / 100, s().hi - 0.01)),
             () => Math.round(s().lo * 100) + "%", "Punto negro (niveles)"),
      slider("Blanco", 0, 100, 1, () => s().hi * 100, (v, b) => (s().hi = b ? 1 : Math.max(v / 100, s().lo + 0.01)),
             () => Math.round(s().hi * 100) + "%", "Punto blanco (niveles)"));
    if (l.id === "lrm" && this.meta.lrm_radii.length) {
      const sel = el("select", { title: "Radio: algo mayor que lo que buscas" });
      this.meta.lrm_radii.forEach((r) => sel.append(el("option", { value: r }, r + " m")));
      bind(sel, () => this.st.lrmR, (v) => { this.st.lrmR = +v; this._loadLrm(+v).then(() => this.changed()); }, "change");
      tools.prepend(el("div", { class: "lrow" }, el("span", { class: "lbl" }, "Radio"), sel));
    }
    if (l.id === "slope")
      tools.append(slider("Máx.", 5, 80, 1, () => this.st.slopeMax, (v, b) => (this.st.slopeMax = b ? 35 : v),
                          () => this.st.slopeMax + "°", "Pendiente que se ve negra"));
    if (l.id === "hypso")
      tools.prepend(el("div", { class: "lrow" },
        el("button", { onclick: () => this.stretchHypsoToView(), title: "Ajusta la paleta a las alturas visibles (A)" }, "Estirar a la vista"),
        el("button", { onclick: () => { this.st.hyp = null; this.changed(); } }, "Toda la zona")));
    if (l.id === "photo") {
      const ph = el("select", { title: "Fotografía" });
      this.meta.photos.forEach((p) => ph.append(el("option", { value: p.id }, p.name)));
      bind(ph, () => this.st.photo || "", (v) => { this.st.photo = v; this.dsCache = {};
        this._setPhoto(v).then(() => this.changed()); }, "change");
      const ds = el("select", { title: "Estiramiento por decorrelación (D)" });
      DS_MODES.forEach((n, i) => ds.append(el("option", { value: i }, n)));
      bind(ds, () => this.st.ds, (v) => { this.st.ds = +v; }, "change");
      const dv = bind(el("input", { type: "checkbox", title: "Calcula la decorrelación solo con lo visible" }),
                      () => this.st.dsView, (v) => { this.st.dsView = v; }, "change");
      tools.prepend(el("div", { class: "lrow" }, el("span", { class: "lbl" }, "Foto"), ph),
        el("div", { class: "lrow" }, el("span", { class: "lbl" }, "Color"), ds),
        slider("Intensidad", 25, 400, 5, () => this.st.dsScale * 100, (v, b) => (this.st.dsScale = b ? 1.5 : v / 100),
               () => this.st.dsScale.toFixed(2), "Escala de DStretch"),
        el("div", { class: "lrow" }, dv, el("span", {}, "DStretch según la vista")));
    }
    row.append(el("div", { class: "lmain" }, eye, solo, name, op, gear), tools);
    this.binds.push(() => {
      const { layers: E } = this.effective();
      row.classList.toggle("sel", this.selected === l.id);
      row.classList.toggle("dim", !E[l.id].on);
      solo.classList.toggle("on", s().solo);
      row.classList.toggle("missing", (l.id === "photo" && !this.meta.photos.length) ||
                                       (l.id === "lrm" && !this.meta.lrm_radii.length) ||
                                       (["svf", "openpos", "openneg"].includes(l.id) && !this.texs[l.id]));
    });
    return row;
  }
  syncUI() {
    if (!this.binds) return;
    for (const b of this.binds) b();
    if (IN_QT) pushState(this);
    const hud = document.getElementById("labHud");
    hud.textContent = `☀ ${Math.round(this.st.az)}° / ${Math.round(this.st.alt)}°  Z×${this.st.z.toFixed(1)}`;
  }

  // ---------------------------------------------------------------- teclado
  onKey(e) {
    const st = this.st, fine = e.shiftKey ? 5 : 15, k = e.key;
    const sel = st.layers[this.selected];
    const pr = PRESETS.find((p) => p.key === k);
    if (pr && !e.ctrlKey && !e.altKey) { this.applyPreset(pr); return true; }
    switch (k.toLowerCase()) {
      case "q": st.az = (st.az - fine + 360) % 360; break;
      case "e": st.az = (st.az + fine) % 360; break;
      case "w": st.alt = clamp(st.alt + (e.shiftKey ? 1 : 5), 1, 90); break;
      case "s": st.alt = clamp(st.alt - (e.shiftKey ? 1 : 5), 1, 90); break;
      case " ": this.solo(this.selected, e.shiftKey); return true;
      case "x": st.z = clamp(st.z * 1.25, 0.5, 32); break;
      case "z": st.z = clamp(st.z / 1.25, 0.5, 32); break;
      case "r": this.setSpin(!this.spin); break;
      case "m": this.mix(); break;
      case "v": sel.on = !sel.on; break;
      case "d": st.ds = (st.ds + 1) % DS_MODES.length; st.layers.photo.on = st.ds > 0 || st.layers.photo.on;
                this.toast(DS_MODES[st.ds]); break;
      case "a": this.stretchHypsoToView(); break;
      case "g": st.gamma = clamp(st.gamma / 1.1, 0.25, 4); break;
      case "h": st.gamma = clamp(st.gamma * 1.1, 0.25, 4); break;
      case "[": st.contrast = clamp(st.contrast / 1.1, 0.25, 4); break;
      case "]": st.contrast = clamp(st.contrast * 1.1, 0.25, 4); break;
      case "b": st.bright = clamp(st.bright - 0.03, -0.5, 0.5); break;
      case "n": st.bright = clamp(st.bright + 0.03, -0.5, 0.5); break;
      case "p": this.exportImage(); return true;
      case "arrowup": case "arrowdown": {
        const i = IDX[this.selected] + (k === "ArrowUp" ? 1 : -1);  // arriba = capa superior
        this.selected = LAYERS[clamp(i, 0, LAYERS.length - 1)].id; break;
      }
      case "+": sel.op = clamp(sel.op + 0.1, 0, 1); sel.on = true; break;
      case "-": sel.op = clamp(sel.op - 0.1, 0, 1); break;
      default: return false;
    }
    this.changed();
    return true;
  }
  lampMove(ev) {
    const r = map.getContainer().getBoundingClientRect();
    const dx = ev.clientX - (r.left + r.width / 2), dy = ev.clientY - (r.top + r.height / 2);
    this.st.az = ((Math.atan2(dx, -dy) * 180) / Math.PI + 360) % 360;
    const d = Math.hypot(dx, dy) / (Math.min(r.width, r.height) / 2);
    this.st.alt = clamp(80 - d * 75, 3, 80);
    this.changed();
  }
}

// Leaflet: ImageOverlay que usa un <canvas> ya creado.
let _CO = null;
function L_CanvasOverlay() {
  if (_CO) return _CO;
  _CO = L.ImageOverlay.extend({
    _initImage() {
      const c = (this._image = this._url);
      L.DomUtil.addClass(c, "leaflet-image-layer");
      if (this._zoomAnimated) L.DomUtil.addClass(c, "leaflet-zoom-animated");
      if (this.options.className) L.DomUtil.addClass(c, this.options.className);
      c.onselectstart = L.Util.falseFn; c.onmousemove = L.Util.falseFn;
    },
  });
  return _CO;
}

// ----------------------------------------------------------- presets propios
function loadCustom() { try { return JSON.parse(localStorage.getItem("lidarlab_presets") || "[]"); } catch { return []; } }
function saveCustom(a) { try { localStorage.setItem("lidarlab_presets", JSON.stringify(a)); } catch { /* */ } }

// ------------------------------------------------------------- ayuda / global
const HELP = [
  ["1 … 9", "presets (0 restablece)"], ["Q / E", "girar la luz (Mayús: fino)"],
  ["W / S", "subir / bajar el sol (Mayús: fino)"], ["L (mantener)", "linterna: la luz sigue al ratón"],
  ["Z / X", "menos / más exageración vertical"], ["R", "luz girando sola"],
  ["↑ / ↓", "elegir capa"], ["Espacio", "ver la capa elegida sola (otra vez: mezcla)"],
  ["Mayús+Espacio / Ctrl+clic S", "añadir capa al solo"], ["M", "ver la mezcla"],
  ["V", "encender/apagar capa elegida"], ["+ / −", "opacidad de la capa elegida"],
  ["D", "cambiar modo DStretch de la foto"], ["A", "estirar alturas a la vista"],
  ["G / H", "gamma − / +"], ["[ / ]", "contraste − / +"], ["B / N", "brillo − / +"],
  ["P", "exportar PNG georreferenciado"], ["F", "ocultar / mostrar paneles"], ["?", "esta ayuda"],
  ["doble clic en barra", "restablecer ese valor"], ["doble clic en nombre", "ver capa sola"],
];
function toggleHelp() {
  const h = document.getElementById("labHelp");
  if (!h.childElementCount)
    h.append(el("b", {}, "Atajos del estudio de relieve"),
             el("table", {}, ...HELP.map(([k, d]) => el("tr", {}, el("td", {}, el("kbd", {}, k)), el("td", {}, d)))),
             el("div", { class: "hint" }, "Haz clic en el mapa para que funcionen los atajos. Esc cierra."));
  h.classList.toggle("show");
}

// ------------------------------------------------- puente con la pestaña Qt «Relieve»
// Dentro de la app el panel HTML se oculta: lo maneja una pestaña nativa del panel lateral.
const IN_QT = typeof qt !== "undefined";
if (IN_QT) document.body.classList.add("qtlab");
function labInfo(lab) {
  const m = lab.meta;
  const ok = (id) => !((id === "photo" && !m.photos.length) || (id === "lrm" && !m.lrm_radii.length) ||
                       (["svf", "openpos", "openneg"].includes(id) && !lab.texs[id]));
  return {
    layers: LAYERS.filter((l) => ok(l.id)).map((l) => ({ id: l.id, name: l.name, hint: l.hint })),
    blends: BLENDS.map((b) => BLEND_ES[b]), ds_modes: DS_MODES,
    presets: PRESETS.map((p) => ({ key: p.key, name: p.name, desc: p.desc })),
    photos: m.photos.map((p) => ({ id: p.id, name: p.name })), lrm_radii: m.lrm_radii,
    info: `${m.width}×${m.height} px · ${m.res_m} m/px MDT · ${m.photos.length} fotos`,
  };
}
function labState(lab) {
  const st = lab.st, layers = {};
  for (const l of LAYERS) { const s = st.layers[l.id]; layers[l.id] = { on: s.on, op: s.op, blend: s.blend, solo: s.solo }; }
  return { az: st.az, alt: st.alt, z: st.z, bright: st.bright, contrast: st.contrast, gamma: st.gamma,
           sat: st.sat, photo: st.photo, ds: st.ds, lrmR: st.lrmR, spin: !!lab.spin, layers,
           solos: lab.effective().solos };
}
let _pushT = 0, _pushPending = null;
function pushState(lab) {
  // la luz girando renderiza 60 veces/s: a Qt le basta con ~10
  const now = performance.now();
  if (now - _pushT > 100) { _pushT = now; py("labState", JSON.stringify(labState(lab))); return; }
  clearTimeout(_pushPending);
  _pushPending = setTimeout(() => { _pushT = performance.now(); if (active === lab) py("labState", JSON.stringify(labState(lab))); }, 120);
}
window.labApi = {
  set(key, v) {
    if (!active) return;
    const st = active.st;
    if (key === "photo") { st.photo = v; active.dsCache = {}; active._setPhoto(v).then(() => active.changed()); return; }
    if (key === "lrmR") { st.lrmR = +v; active._loadLrm(+v).then(() => active.changed()); return; }
    if (key === "ds") active.dsCache = {};
    st[key] = v; active.changed();
  },
  layer(id, key, v) {
    if (!active) return;
    const s = active.st.layers[id]; s[key] = v;
    if (key === "op" || key === "blend") s.on = true;
    active.selected = id; active.changed();
  },
  preset(k) { const pr = PRESETS.find((p) => p.key === k); if (active && pr) active.applyPreset(pr); },
  solo(id, add) { if (active) active.solo(id, !!add); },
  mix() { if (active) active.mix(); },
  spin(on) { if (active) active.setSpin(!!on); },
  exportImage() { if (active) active.exportImage(); },
  help() { toggleHelp(); },
};

let active = null;
window.addLab = async function (meta, key, group) {
  if (active && active.rec) removeLayer(active.rec.id);
  active = new Lab(meta, key, group);
  try { await active.init(); window.lab = active; map.keyboard.disable(); }
  catch (e) { py("log", "Estudio de relieve no disponible: " + e.message); console.error(e); active = null; }
};
window.removeLab = function (id) {
  if (!active || !active.rec || active.rec.id !== id) return;
  if (active.setSpin) active.setSpin(false);
  active = null; window.lab = null;
  const P = document.getElementById("lab");
  P.innerHTML = ""; P.style.display = "none";
  document.getElementById("labHud").textContent = "";
  map.keyboard.enable();
  if (IN_QT) py("labReady", "");
};
const typing = (e) => /^(INPUT|SELECT|TEXTAREA)$/.test(e.target.tagName) && e.target.type !== "range"
                       && e.target.type !== "checkbox";
document.addEventListener("keydown", (e) => {
  if (typing(e)) return;
  if (e.key === "?") { toggleHelp(); e.preventDefault(); return; }
  if (e.key === "Escape") { document.getElementById("labHelp").classList.remove("show"); return; }
  if (e.key.toLowerCase() === "f" && !e.ctrlKey) { document.body.classList.toggle("clean"); return; }
  if (!active) return;
  if (e.key === " " && e.target.blur && e.target !== document.body) e.target.blur();
  if (e.key.toLowerCase() === "l") { active.lamp = true; map.getContainer().classList.add("lamp"); return; }
  if (e.ctrlKey || e.metaKey || e.altKey) return;
  if (active.onKey(e)) e.preventDefault();
});
document.addEventListener("keyup", (e) => {
  if (active && e.key.toLowerCase() === "l") { active.lamp = false; map.getContainer().classList.remove("lamp"); }
});
map.getContainer().addEventListener("mousemove", (e) => { if (active && active.lamp) active.lampMove(e); });
map.on("moveend", () => { if (active && active.st.dsView && active.st.ds) active.changed(); });
})();
