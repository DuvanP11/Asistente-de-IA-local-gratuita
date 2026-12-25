"""La mascota de Flux en la terminal: `NovaPet` de nova_code_pet.html, portada.

El HTML dibuja en un <canvas>; aquí se dibuja exactamente lo mismo —mismas
figuras, mismas medidas, mismos colores y degradados— en una rejilla de
píxeles, y cada línea de la terminal pinta dos filas con medio bloque (▀).
Las coordenadas son las del canvas original (radio 42, ojos a ±14, antena de
14…), escaladas por `ESCALA` al pintar.

Lo que no puede venir del navegador: el ratón (los ojos miran al texto del
banner), el D-pad, el sonido y el modal. Lo demás sí: flotación, parpadeo,
tentáculos ondulando, estela de partículas y las cuatro emociones.

Se dibuja con supermuestreo (`SUB`×`SUB` muestras por píxel), porque a este
tamaño un píxel equivale a ~5 unidades del canvas y sin él los ojos y los
tentáculos aparecen y desaparecen según caigan en la rejilla.
"""

from __future__ import annotations

import math
import random
import time

import numpy as np
from rich.style import Style
from rich.text import Text

ESCALA = 0.17            # píxeles de terminal por unidad del canvas
SUB = 4                  # supermuestreo por eje
ANCHO, ALTO = 18, 26     # píxeles; ALTO par: cada línea son dos filas
# Fondo que se asume para mezclar lo semitransparente (sombra, brillo neón,
# partículas que se apagan). Terminal.app oscuro anda por aquí.
FONDO = (0.12, 0.12, 0.12)


def _rgb(h: str) -> np.ndarray:
    h = h.lstrip("#")
    return np.array([int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)])


CIAN = _rgb("#00F2FE")
AZUL_CLARO = _rgb("#38BDF8")
BLANCO = _rgb("#FFFFFF")
ANTENA = _rgb("#E0F2FE")
NOCHE = _rgb("#0F172A")
# Degradado del cuerpo: Azul claro → medio → oscuro → Índigo nocturno.
_PARADAS = (0.0, 0.4, 0.85, 1.0)
_COLORES_CUERPO = np.stack([_rgb(c) for c in
                            ("#38BDF8", "#0284C7", "#0369A1", "#00172D")])


class NovaPet:
    """Misma máquina de estados que la clase JS; `time` avanza igual."""

    def __init__(self) -> None:
        # El centro del cuerpo, en unidades del canvas relativas a la rejilla.
        self.x = ANCHO / 2 / ESCALA
        # 70 unidades de margen arriba: antena (58) más la flotación (6).
        self.y = 70
        self.radius = 42
        self.emotion = "normal"      # 'normal', 'happy', 'code', 'sleep'
        self.time = 0.0
        self.blink_timer = 0
        self.is_blinking = False
        self.particles: list[dict] = []
        self.tentacles = [
            {"angleOffset": -0.6, "len": 35},
            {"angleOffset": 0.0, "len": 45},
            {"angleOffset": 0.6, "len": 35},
        ]
        # Hacia dónde mira: en el navegador es el ratón; aquí, el texto.
        self.look_angle = 0.0

        # Rejilla de muestras, en unidades del canvas.
        xs = (np.arange(ANCHO * SUB) + 0.5) / SUB / ESCALA
        ys = (np.arange(ALTO * SUB) + 0.5) / SUB / ESCALA
        self._px, self._py = np.meshgrid(xs, ys)

    # ── Lógica: la de update() del JS ────────────────────────────────
    def spawn_burst(self, x: float, y: float, count: int = 8) -> None:
        for _ in range(count):
            angle = random.random() * math.pi * 2
            speed = 1 + random.random() * 4
            self.particles.append({
                "x": x, "y": y,
                "vx": math.cos(angle) * speed, "vy": math.sin(angle) * speed,
                "life": 1.0, "decay": 0.02 + random.random() * 0.03,
                "size": 2 + random.random() * 4,
                "color": CIAN if random.random() > 0.5 else AZUL_CLARO,
            })

    def update(self) -> None:
        """Un fotograma de los 60 por segundo del navegador."""
        self.time += 0.05
        self.blink_timer += 1
        if self.blink_timer > 180:            # cada 3 segundos
            self.is_blinking = True
            if self.blink_timer > 192:
                self.is_blinking = False
                self.blink_timer = 0
        for p in self.particles:
            p["x"] += p["vx"]
            p["y"] += p["vy"]
            p["life"] -= p["decay"]
        self.particles = [p for p in self.particles if p["life"] > 0]

    # ── Dibujo: el de draw() del JS ──────────────────────────────────
    def draw(self) -> list[Text]:
        self._lienzo = np.zeros(self._px.shape + (4,))   # RGBA premultiplicado
        float_offset = math.sin(self.time * 2) * 6
        current_y = self.y + float_offset
        self._draw_shadow(current_y, float_offset)
        self._draw_particles()
        self._draw_tentacles(self.x, current_y)
        self._draw_body(self.x, current_y)
        self._draw_face(self.x, current_y)
        self._draw_aura(self.x, current_y)
        return self._a_texto()

    def _draw_shadow(self, current_y: float, float_offset: float) -> None:
        s = max(0.3, 1 - float_offset / 30)
        rx, ry = self.radius * 0.8 * s, 8 * s
        dentro = (((self._px - self.x) / rx) ** 2
                  + ((self._py - (current_y + 50)) / ry) ** 2) <= 1
        self._pintar(dentro * 0.15, CIAN)

    def _draw_particles(self) -> None:
        for p in self.particles:
            r = max(p["size"], _minimo(0.55))
            dentro = np.hypot(self._px - p["x"], self._py - p["y"]) <= r
            self._pintar(dentro * p["life"], p["color"])

    def _draw_tentacles(self, x: float, y: float) -> None:
        ancho = max(4, _minimo(1.4))
        for i, t in enumerate(self.tentacles):
            wave = math.sin(self.time * 3 + i) * 8
            sx = x + math.cos(math.pi / 2 + t["angleOffset"]) * (self.radius * 0.6)
            sy = y + math.sin(math.pi / 2 + t["angleOffset"]) * (self.radius * 0.6)
            ex = sx + math.sin(self.time * 2 + i) * 10
            ey = sy + t["len"] + wave
            cx = (sx + ex) / 2 + math.cos(self.time + i) * 12
            cy = (sy + ey) / 2
            # Curva cuadrática como polilínea; `u` es la posición a lo largo
            # de la curva, que hace de coordenada del degradado lineal.
            ts = np.linspace(0, 1, 17)
            bx = (1 - ts) ** 2 * sx + 2 * (1 - ts) * ts * cx + ts ** 2 * ex
            by = (1 - ts) ** 2 * sy + 2 * (1 - ts) * ts * cy + ts ** 2 * ey
            dist, u = _distancia_polilinea(self._px, self._py, bx, by)
            # Degradado #00F2FE → rgba(15, 23, 42, 0).
            alfa = (dist <= ancho / 2) * (1 - u)
            color = CIAN[None, None, :] * (1 - u[..., None]) + NOCHE * u[..., None]
            self._pintar(alfa, color)

    def _draw_body(self, x: float, y: float) -> None:
        d = np.hypot(self._px - x, self._py - y)
        t = _gradiente_radial(self._px, self._py, x - 12, y - 12, 5,
                              x, y, self.radius)
        color = np.stack([np.interp(t, _PARADAS, _COLORES_CUERPO[:, c])
                          for c in range(3)], axis=-1)
        self._pintar((d <= self.radius) * 1.0, color)
        # Borde neón de 2.5.
        ancho = max(2.5, _minimo(0.9))
        self._pintar((np.abs(d - self.radius) <= ancho / 2) * 1.0, CIAN)

    def _draw_face(self, x: float, y: float) -> None:
        eye_dist = 6
        look_x = math.cos(self.look_angle) * eye_dist
        look_y = math.sin(self.look_angle) * eye_dist
        eye_offset = 14
        trazo = max(3, _minimo(0.9))

        if self.emotion == "sleep":
            for ex in (x - eye_offset, x + eye_offset):
                self._arco(ex, y - 2, 6, 0.1 * math.pi, 0.9 * math.pi,
                           trazo, AZUL_CLARO)
            return

        if self.emotion == "code":
            # '<' y '>' en Fira Code 13px, como dos trazos cada uno.
            ancho = max(2.5, _minimo(0.9))
            for cx, signo in ((x - eye_offset + look_x, 1),
                              (x + eye_offset + look_x, -1)):
                cy = y - 2 + look_y
                punta = (cx - 3.5 * signo, cy)
                for extremo in ((cx + 3.5 * signo, cy - 4.5),
                                (cx + 3.5 * signo, cy + 4.5)):
                    self._segmento(*punta, *extremo, ancho, CIAN)
            return

        for ex in (x - eye_offset, x + eye_offset):
            ey = y - 4
            if self.is_blinking:
                self._segmento(ex - 6, ey, ex + 6, ey, trazo, CIAN)
            elif self.emotion == "happy":
                self._arco(ex, ey + 2, 7, math.pi, 2 * math.pi, trazo, CIAN)
            else:
                ojo = np.hypot(self._px - (ex + look_x),
                               self._py - (ey + look_y)) <= max(7, _minimo(1.5))
                self._pintar(ojo * 1.0, CIAN)
                brillo = np.hypot(self._px - (ex + look_x + 2),
                                  self._py - (ey + look_y - 2)) <= max(2.5, _minimo(0.7))
                self._pintar(brillo * 1.0, BLANCO)

        if self.emotion == "happy":
            self._arco(x, y + 8, 5, 0, math.pi, max(2, _minimo(0.9)), AZUL_CLARO)

    def _draw_aura(self, x: float, y: float) -> None:
        self._segmento(x, y - self.radius, x, y - self.radius - 14,
                       max(3, _minimo(0.9)), CIAN)
        esfera = np.hypot(self._px - x, self._py - (y - self.radius - 16)) <= 4
        self._pintar(esfera * 1.0, ANTENA)

    # ── Primitivas ───────────────────────────────────────────────────
    def _pintar(self, alfa, color) -> None:
        """Compone `color` con opacidad `alfa` encima de lo ya pintado."""
        alfa = np.asarray(alfa, dtype=float)[..., None]
        color = np.broadcast_to(color, self._lienzo.shape[:2] + (3,))
        self._lienzo[..., :3] = color * alfa + self._lienzo[..., :3] * (1 - alfa)
        self._lienzo[..., 3:] = alfa + self._lienzo[..., 3:] * (1 - alfa)

    def _segmento(self, x0, y0, x1, y1, ancho, color) -> None:
        dist, _ = _distancia_polilinea(self._px, self._py,
                                       np.array([x0, x1]), np.array([y0, y1]))
        self._pintar((dist <= ancho / 2) * 1.0, color)

    def _arco(self, cx, cy, r, a0, a1, ancho, color) -> None:
        """arc() del canvas: y hacia abajo, ángulos crecientes de a0 a a1."""
        d = np.hypot(self._px - cx, self._py - cy)
        ang = np.mod(np.arctan2(self._py - cy, self._px - cx) - a0, 2 * math.pi)
        dentro = (np.abs(d - r) <= ancho / 2) & (ang <= a1 - a0)
        self._pintar(dentro * 1.0, color)

    def _a_texto(self) -> list[Text]:
        # Promedio de las SUB×SUB muestras de cada píxel.
        l = self._lienzo.reshape(ALTO, SUB, ANCHO, SUB, 4).mean(axis=(1, 3))
        alfa = l[..., 3]
        rgb = l[..., :3] + np.array(FONDO) * (1 - alfa[..., None])
        visible = alfa >= 0.12

        def hexa(fila, col):
            r, g, b = (np.clip(rgb[fila, col], 0, 1) * 255).round().astype(int)
            return f"#{r:02x}{g:02x}{b:02x}"

        lineas = []
        for f in range(0, ALTO, 2):
            linea = Text()
            for c in range(ANCHO):
                arriba, abajo = visible[f, c], visible[f + 1, c]
                if arriba and abajo:
                    linea.append("▀", Style(color=hexa(f, c), bgcolor=hexa(f + 1, c)))
                elif arriba:
                    linea.append("▀", Style(color=hexa(f, c)))
                elif abajo:
                    linea.append("▄", Style(color=hexa(f + 1, c)))
                else:
                    linea.append(" ")
            lineas.append(linea)
        return lineas


def _minimo(px: float) -> float:
    """Tamaño mínimo en unidades del canvas para que ocupe `px` píxeles."""
    return px / ESCALA


def _distancia_polilinea(px, py, xs, ys):
    """Distancia de cada muestra a la polilínea y su posición (0‥1) en ella."""
    mejor = np.full(px.shape, np.inf)
    u = np.zeros(px.shape)
    n = len(xs) - 1
    for i in range(n):
        ax, ay, bx, by = xs[i], ys[i], xs[i + 1], ys[i + 1]
        dx, dy = bx - ax, by - ay
        largo2 = dx * dx + dy * dy or 1e-9
        t = np.clip(((px - ax) * dx + (py - ay) * dy) / largo2, 0, 1)
        d = np.hypot(px - (ax + t * dx), py - (ay + t * dy))
        mas_cerca = d < mejor
        mejor = np.where(mas_cerca, d, mejor)
        u = np.where(mas_cerca, (i + t) / n, u)
    return mejor, u


def _gradiente_radial(px, py, x0, y0, r0, x1, y1, r1):
    """createRadialGradient del canvas: el mayor t con |p − c(t)| = r(t)."""
    cdx, cdy, dr = x1 - x0, y1 - y0, r1 - r0
    pdx, pdy = px - x0, py - y0
    a = cdx * cdx + cdy * cdy - dr * dr
    b = pdx * cdx + pdy * cdy + r0 * dr
    c = pdx * pdx + pdy * pdy - r0 * r0
    raiz = np.sqrt(np.maximum(b * b - a * c, 0))
    t1, t2 = (b + raiz) / a, (b - raiz) / a
    t = np.maximum(np.where(r0 + t1 * dr >= 0, t1, -np.inf),
                   np.where(r0 + t2 * dr >= 0, t2, -np.inf))
    return np.clip(t, 0, 1)


def animar(pintar, segundos: float = 2.6, fps: int = 20) -> None:
    """La entrada: aparece con una ráfaga (el clic del HTML), flota,
    parpadea una vez y se queda quieta en el último fotograma.

    `pintar(lineas_de_la_mascota)` devuelve lo que hay que mostrar; así el
    banner decide cómo va el texto al lado.
    """
    from rich.live import Live

    from nova.novacode.render import console

    pet = NovaPet()
    pet.blink_timer = 100            # que el parpadeo caiga dentro de la entrada
    pet.spawn_burst(pet.x, pet.y, 12)
    por_fotograma = max(1, round(60 / fps))   # el JS va a 60 fps

    if not console.is_terminal:
        console.print(pintar(pet.draw()))
        return

    with Live(pintar(pet.draw()), console=console, auto_refresh=False,
              transient=False) as live:
        try:
            fin = time.monotonic() + segundos
            while time.monotonic() < fin:
                inicio = time.monotonic()
                for _ in range(por_fotograma):
                    pet.update()
                live.update(pintar(pet.draw()), refresh=True)
                time.sleep(max(0, 1 / fps - (time.monotonic() - inicio)))
        except KeyboardInterrupt:
            pass
        # Último fotograma en reposo: sin partículas ni ojos cerrados.
        pet.particles.clear()
        pet.is_blinking = False
        pet.time = math.pi / 2       # flotando en el punto medio
        live.update(pintar(pet.draw()), refresh=True)
