"""Eventos del mundo que usa M3 (docs/m3.md) — incendio que se propaga, obstáculo nuevo y rocas que salen.

También recibe eventos desde fuera (``inyectar``), por ejemplo los que dispara el usuario en Unity o la otra
persona conectada desde su navegador: un incendio, una roca, una avioneta que se estrella o un tractor que se
descompone o explota. Con ``azar`` activo (el juego, mientras nadie esté conectado) los saca solos: sobre todo
rocas; menos, incendios; menos aún, avionetas y fallas.

Esta clase es la "verdad" del ambiente. Los agentes no la consultan directo — los tractores la
perciben en su radio (con errores) y el coordinador la ve desde arriba por sectores.

Mientras los eventos estén apagados no se crea ningún generador aleatorio ni se toca el campo,
así que M0, M1 y M2 dan exactamente lo mismo que antes.

Las semillas de los eventos son propias (no usan `model.random`) — el incendio arranca en la
misma celda y se propaga con los mismos números aleatorios en M2 y en M3, y solo cambia si
alguien lo apaga.
"""

import random

import numpy as np

from .campo import LIBRE, OBSTACULO, QUEMADA

VECINOS4 = ((0, 1), (0, -1), (1, 0), (-1, 0))
TIPOS_AZAR = ("roca", "incendio", "avioneta", "falla", "explosion")
# Quién provocó un evento (para el registro): Unity, la otra persona conectada o el azar
QUIEN = {"azar": "salió al azar", "remoto": "lo mandó la otra persona"}


class Eventos:
    def __init__(self, modelo, parametros, reportes_falsos=False):
        self.m = modelo
        campo = modelo.campo
        self.inc = parametros["incendio"]
        self.obs = parametros["obstaculo_nuevo"]
        self.roc = parametros.get("rocas") or {"activo": False}
        self.azar = parametros.get("azar") or {"activo": False}
        # Con reportes falsos también se encienden la percepción y sus generadores, aunque no haya eventos.
        # En vivo (Unity) los eventos se encienden aunque ninguno esté programado, para poder inyectarlos.
        en_vivo = bool(getattr(modelo, "en_vivo", False))
        self.activo = bool(self.inc["activo"] or self.obs["activo"] or self.roc["activo"] or self.azar["activo"]
                           or reportes_falsos or en_vivo)
        semilla = int(modelo.cfg["semilla"])
        # Fuego — celda -> paso en que se apaga sola. Historia para la vista 2D — t_fin_fuego.
        self.fuego = {}
        self.t_fin_fuego = np.full((campo.ancho, campo.alto), -1, dtype=np.int32)
        self.apagadas = set()          # celdas que apagó la pipa (no se consumieron solas)
        self.quemadas = set()          # todas las celdas que alguna vez ardieron
        self.celdas_obstaculo = set()  # celdas del obstáculo nuevo (perdidas para el trabajo)
        self.t_incendio = -1
        self.t_obstaculo = -1
        self.t_fuego_extinto = -1
        self.origen = None
        self.rect_obstaculo = None
        self.rocas = []                # [{"id", "celdas", "t", "origen"}] — rocas y escombros que salieron
        self.quitadas = set()          # celdas de rocas que la grúa ya quitó
        self.n_rocas = 0
        self.cola = []                 # eventos inyectados desde fuera, se aplican al inicio del paso
        self.inyectados = []           # historia de lo inyectado (para el registro y Unity)
        self.cambios = {"fuego_on": [], "fuego_off": [], "rocas_on": [], "rocas_off": []}   # del paso actual
        self.azar_pausado = False      # el servidor lo prende mientras alguien esté conectado mandando eventos
        self.delegar_avioneta = False  # en vivo con Unity: la avioneta del azar o de la otra persona la anima Unity
        self.pedidos = []              # avionetas pedidas a Unity (corre la cinemática y al chocar la manda)
        self.pedidos_llegados = 0      # de esas, las que ya se estrellaron
        self.n_azar = 0                # eventos que salieron al azar
        if not self.activo:
            return
        elegir = random.Random(semilla * 7919 + 101)
        self.rng_fuego = np.random.default_rng(semilla * 7919 + 211)
        self.rng_percepcion = random.Random(semilla * 7919 + 307)
        self.rng_falsos = random.Random(semilla * 7919 + 401)
        if self.inc["activo"]:
            self.origen = self._elegir_origen(elegir)
        if self.obs["activo"]:
            self.rect_obstaculo = self._elegir_rectangulo(elegir)
        self.rng_rocas = random.Random(semilla * 7919 + 503)
        self.rng_azar = random.Random(semilla * 7919 + 601)

    # ------------------------------------------------------------------ lugar de cada evento
    def _libre_de_obstaculos(self, celdas):
        campo = self.m.campo
        return all(campo.estado(c) != OBSTACULO for c in celdas)

    def _elegir_origen(self, rng):
        campo = self.m.campo
        for _ in range(500):
            x = rng.randint(1, max(1, campo.ancho - 2))
            y = rng.randint(campo.y0 + 2, max(campo.y0 + 2, campo.y1 - 2))
            if self._libre_de_obstaculos([(x, y)]):
                return (x, y)
        return None

    def _elegir_rectangulo(self, rng):
        campo = self.m.campo
        w, h = int(self.obs["ancho"]), int(self.obs["alto"])
        if campo.ancho - w - 1 < 1 or campo.y1 - h - 1 < campo.y0 + 2:
            return None
        for _ in range(500):
            x = rng.randint(1, campo.ancho - w - 1)
            y = rng.randint(campo.y0 + 2, campo.y1 - h - 1)
            anillo = [(i, j) for i in range(x - 1, x + w + 1) for j in range(y - 1, y + h + 1)
                      if 0 <= i < campo.ancho and 0 <= j < campo.alto]
            if self._libre_de_obstaculos(anillo):
                return (x, y, w, h)
        return None

    # ------------------------------------------------------------------ dinámica
    def paso(self, t):
        if not self.activo:
            return
        self.cambios = {"fuego_on": [], "fuego_off": [], "rocas_on": [], "rocas_off": []}
        m = self.m
        frac = m.campo.n_sembradas / m.campo.n_trabajo
        ocupadas = {tr.pos for tr in m.orden}
        if self.cola:
            pendientes, self.cola = self.cola, []
            for ev in pendientes:
                self._aplicar_inyectado(ev, t, ocupadas)
        az = self.azar
        if az["activo"] and not self.azar_pausado and frac >= az["cobertura_disparo"] and \
                (not az["max_eventos"] or self.n_azar < az["max_eventos"]) and \
                self.rng_azar.random() < 1.0 / max(1, az["cada_pasos"]):
            self._evento_al_azar(t, ocupadas)
        if self.roc["activo"] and frac >= self.roc["cobertura_disparo"] and \
                sum(1 for r in self.rocas if r["origen"] == "terreno") < self.roc["max_rocas"] and \
                self.rng_rocas.random() < 1.0 / max(1, self.roc["cada_pasos"]):
            self._roca_al_azar(t, ocupadas)
        if self.origen is not None and self.t_incendio < 0 and frac >= self.inc["cobertura_disparo"]:
            if self.origen not in ocupadas and self._encender(self.origen, t):
                self.t_incendio = t
                m.anotar_verdad(t, "incendio", f"Empieza un incendio en {list(self.origen)}")
        if self.rect_obstaculo is not None and self.t_obstaculo < 0 and frac >= self.obs["cobertura_disparo"]:
            x, y, w, h = self.rect_obstaculo
            celdas = {(i, j) for i in range(x, x + w) for j in range(y, y + h)}
            if not (celdas & ocupadas) and not (celdas & m.bloqueadas):
                nuevas = m.campo.poner_obstaculo(x, y, w, h, t)
                self.celdas_obstaculo |= set(nuevas)
                self.cambios["rocas_on"].append({"id": -1, "celdas": [list(c) for c in nuevas], "tipo": "obstaculo"})
                for c in celdas:
                    self.fuego.pop(c, None)
                self.t_obstaculo = t
                m.anotar_verdad(t, "obstaculo", f"Aparece un obstáculo de {w}x{h} en {[x, y]}")
        if self.fuego:
            self._propagar(t, ocupadas)

    def _encender(self, c, t):
        if self.m.campo.quemar(c, t):
            self.fuego[c] = t + int(self.inc["duracion_pasos"])
            self.quemadas.add(c)
            self.cambios["fuego_on"].append(c)
            return True
        return False

    def _propagar(self, t, ocupadas):
        campo = self.m.campo
        # Siempre se sacan los mismos números por paso — la propagación no depende del mecanismo
        u = self.rng_fuego.random((campo.ancho, campo.alto, 4))
        p = self.inc["prob_propagacion"]
        nuevas = []
        for (x, y) in sorted(self.fuego):
            for k, (dx, dy) in enumerate(VECINOS4):
                v = (x + dx, y + dy)
                if not (0 <= v[0] < campo.ancho and campo.y0 <= v[1] <= campo.y1):
                    continue
                if u[x, y, k] < p and v not in ocupadas and campo.estado(v) not in (QUEMADA, OBSTACULO):
                    nuevas.append(v)
        for v in nuevas:
            self._encender(v, t)
        for c in [c for c, t_fin in self.fuego.items() if t_fin <= t]:
            del self.fuego[c]
            self.t_fin_fuego[c] = t
            self.cambios["fuego_off"].append(c)
        self._revisar_extinto(t)

    def apagar(self, c, t):
        """La pipa apaga una celda que arde. True si estaba ardiendo."""
        if c not in self.fuego:
            return False
        del self.fuego[c]
        self.t_fin_fuego[c] = t
        self.apagadas.add(c)
        self.cambios["fuego_off"].append(c)
        # Apagar fuego es avance: la corrida no está estancada aunque nadie siembre mientras tanto
        self.m.ultimo_progreso = max(self.m.ultimo_progreso, t)
        self._revisar_extinto(t)
        return True

    def _revisar_extinto(self, t):
        if not self.fuego and self.t_incendio >= 0 and self.t_fuego_extinto < 0:
            self.t_fuego_extinto = t
            self.m.anotar_verdad(t, "incendio", "Ya no queda fuego en el campo")

    # ------------------------------------------------------------------ rocas
    def _lugar_roca(self, rng, w, h, ocupadas, radio=1):
        """Rectángulo de trabajo (sin tractores a menos de `radio` celdas ni obstáculos) para una roca nueva."""
        campo = self.m.campo
        cerca = {(p[0] + dx, p[1] + dy) for p in ocupadas for dx in range(-radio, radio + 1)
                 for dy in range(-radio, radio + 1)}
        for _ in range(200):
            x = rng.randint(0, max(0, campo.ancho - w))
            y = rng.randint(campo.y0 + 1, max(campo.y0 + 1, campo.y1 - h))
            celdas = [(i, j) for i in range(x, x + w) for j in range(y, y + h)]
            if all(0 <= i < campo.ancho and campo.y0 <= j <= campo.y1 and campo.estado((i, j)) != OBSTACULO
                   and (i, j) not in cerca and (i, j) not in self.fuego and (i, j) not in self.m.bloqueadas
                   for i, j in celdas):
                return x, y
        return None

    def _roca_al_azar(self, t, ocupadas):
        rng = self.rng_rocas
        lado = int(self.roc["tam_max"])
        w, h = rng.randint(1, lado), rng.randint(1, lado)
        lugar = self._lugar_roca(rng, w, h, ocupadas)
        if lugar is not None:
            self.poner_roca(lugar[0], lugar[1], w, h, t, "terreno")

    def poner_roca(self, x, y, w, h, t, origen="terreno"):
        """Sale una roca (o los escombros de la avioneta) en el rectángulo; devuelve su id o None."""
        m = self.m
        nuevas = m.campo.poner_obstaculo(x, y, w, h, t)
        if not nuevas:
            return None
        self.n_rocas += 1
        for c in nuevas:
            self.fuego.pop(c, None)
        self.celdas_obstaculo |= set(nuevas)
        self.quitadas -= set(nuevas)
        roca = {"id": self.n_rocas, "celdas": nuevas, "t": int(t), "origen": origen}
        self.rocas.append(roca)
        self.cambios["rocas_on"].append({"id": roca["id"], "celdas": [list(c) for c in nuevas], "tipo": origen})
        texto = {"terreno": "Sale una roca", "avioneta": "Quedan los restos de la avioneta",
                 "unity": "Aparece una roca"}.get(origen, "Aparece un obstáculo")
        m.anotar_verdad(t, "roca", f"{texto} de {w}x{h} en {[x, y]}")
        return roca["id"]

    def quitar_celdas(self, celdas, t):
        """La grúa levanta la roca: esas celdas vuelven a ser de trabajo (sin surcar). Devuelve las quitadas."""
        m = self.m
        campo = m.campo
        quitadas = []
        for c in celdas:
            c = tuple(c)
            if c not in self.celdas_obstaculo or campo.estado(c) != OBSTACULO:
                continue
            self.celdas_obstaculo.discard(c)
            self.quitadas.add(c)
            campo.est[c[0]][c[1]] = LIBRE
            campo.t_surcado[c] = -1
            campo.t_sembrado[c] = -1
            quitadas.append(c)
        if quitadas:
            ids = sorted({r["id"] for r in self.rocas if set(r["celdas"]) & set(quitadas)})
            self.cambios["rocas_off"].append({"ids": ids, "celdas": [list(c) for c in quitadas]})
            m.ultimo_progreso = max(m.ultimo_progreso, t)
            m.anotar_verdad(t, "roca", f"La grúa quita la roca de {[list(c) for c in quitadas[:4]]}")
        return quitadas

    # ------------------------------------------------------------------ eventos al azar
    def _evento_al_azar(self, t, ocupadas):
        """Saca un evento al azar con los pesos de `azar` y lo aplica como si viniera de fuera (origen "azar")."""
        rng, az = self.rng_azar, self.azar
        pesos = [max(0.0, float(az.get(f"peso_{k}", 0.0))) for k in TIPOS_AZAR]
        if sum(pesos) <= 0:
            return
        tipo = rng.choices(TIPOS_AZAR, weights=pesos)[0]
        if self.fuego and tipo in ("incendio", "avioneta", "explosion"):
            tipo = "roca"   # ya hay un incendio: no se le echa otro encima
        ev = self._evento_azar(tipo, ocupadas)
        if ev is None:
            return
        hecho = self._aplicar_inyectado(ev, t, ocupadas, registrar=False)
        if hecho is not None and not hecho["aplicado"] and tipo in ("falla", "explosion"):
            # Ahorita no se puede descomponer ninguno (ya hay uno descompuesto, o es el último): sale una roca
            ev = self._evento_azar("roca", ocupadas)
            hecho = self._aplicar_inyectado(ev, t, ocupadas, registrar=False) if ev else None
        if hecho is None:
            self.n_azar += 1 if self.pedidos and self.pedidos[-1]["t"] == t else 0   # avioneta pedida a Unity
            return
        if hecho["aplicado"]:
            self.n_azar += 1
            self.inyectados.append(hecho)

    def _evento_azar(self, tipo, ocupadas):
        rng = self.rng_azar
        ev = {"tipo": tipo, "origen": "azar"}
        if tipo == "roca":
            lado = max(1, int(self.roc.get("tam_max", 2)))
            w, h = rng.randint(1, lado), rng.randint(1, lado)
            lugar = self._lugar_roca(rng, w, h, ocupadas)
            if lugar is None:
                return None
            ev.update(x=lugar[0], y=lugar[1], ancho=w, alto=h)
        elif tipo in ("incendio", "avioneta"):
            k = 2 if tipo == "avioneta" else 1
            lugar = self._lugar_roca(rng, k, k, ocupadas, radio=5) or self._lugar_roca(rng, k, k, ocupadas)
            if lugar is None:
                return None
            ev.update(x=lugar[0], y=lugar[1])
        else:
            ev["tractor"] = ""
        return ev

    # ------------------------------------------------------------------ eventos desde fuera (Unity)
    def inyectar(self, evento):
        """Encola un evento externo; se aplica al inicio del siguiente paso. evento = dict con "tipo"."""
        self.cola.append(dict(evento))

    def _celda_valida(self, x, y):
        campo = self.m.campo
        x = min(max(int(x), 0), campo.ancho - 1)
        y = min(max(int(y), campo.y0), campo.y1)
        return x, y

    def _aplicar_inyectado(self, ev, t, ocupadas, registrar=True):
        """Aplica un evento de fuera. Devuelve lo que pasó (o None si la avioneta se le pidió a Unity)."""
        m = self.m
        tipo = ev.get("tipo")
        hecho = {"t": int(t), **ev, "aplicado": False, "motivo": ""}
        quien = QUIEN.get(ev.get("origen") or ev.get("por"), "lo provocó el usuario")
        if tipo == "incendio":
            c = self._celda_valida(ev.get("x", 0), ev.get("y", 0))
            cand = sorted((abs(c[0] - i) + abs(c[1] - j), (i, j)) for i in range(c[0] - 3, c[0] + 4)
                          for j in range(c[1] - 3, c[1] + 4)
                          if 0 <= i < m.campo.ancho and m.campo.y0 <= j <= m.campo.y1
                          and (i, j) not in ocupadas and m.campo.estado((i, j)) not in (OBSTACULO, QUEMADA))
            if cand and self._encender(cand[0][1], t):
                hecho.update(aplicado=True, x=cand[0][1][0], y=cand[0][1][1])
                if self.t_incendio < 0:
                    self.t_incendio = t
                self.t_fuego_extinto = -1
                m.anotar_verdad(t, "incendio", f"Empieza un incendio en {list(cand[0][1])} ({quien})")
            else:
                hecho["motivo"] = "ahí no hay nada que se pueda quemar (ya está quemado, es roca o hay tractores)"
        elif tipo == "roca":
            x, y = self._celda_valida(ev.get("x", 0), ev.get("y", 0))
            w, h = max(1, int(ev.get("ancho", 1))), max(1, int(ev.get("alto", 1)))
            libre = all((i, j) not in ocupadas for i in range(x, x + w) for j in range(y, y + h))
            lugar = (x, y) if libre else self._lugar_roca(random.Random(t), w, h, ocupadas)
            if lugar is not None:
                rid = self.poner_roca(lugar[0], lugar[1], w, h, t,
                                      "terreno" if ev.get("origen") == "azar" else "unity")
                hecho.update(aplicado=rid is not None, x=lugar[0], y=lugar[1], id=rid)
            if not hecho["aplicado"]:
                hecho["motivo"] = "no hay lugar libre para la roca ahí"
        elif tipo == "avioneta":
            x, y = self._celda_valida(ev.get("x", 0), ev.get("y", 0))
            x = min(x, m.campo.ancho - 2)
            y = min(y, m.campo.y1 - 1)
            if self.delegar_avioneta and ev.get("origen") in QUIEN:
                # En el juego: Unity corre la cinemática y, al estrellarse, manda la avioneta (con "por")
                self.pedidos.append({"id": len(self.pedidos) + 1, "tipo": "avioneta", "x": x, "y": y,
                                     "origen": ev["origen"], "t": int(t)})
                m.anotar_verdad(t, "avioneta", f"Una avioneta sin control viene hacia {[x, y]} ({quien})")
                return None
            if any((i, j) in ocupadas for i in range(x, x + 2) for j in range(y, y + 2)):
                lugar = self._lugar_roca(random.Random(t), 2, 2, ocupadas)
                x, y = lugar if lugar else (x, y)
            if ev.get("por") in QUIEN:
                self.pedidos_llegados += 1
            m.anotar_verdad(t, "avioneta", f"Se estrella una avioneta en {[x, y]}"
                                           + (f" ({quien})" if (ev.get("origen") or ev.get("por")) in QUIEN else ""))
            rid = self.poner_roca(x, y, 2, 2, t, "avioneta")
            prendidas = 0
            for (i, j) in ((x - 1, y), (x + 2, y + 1), (x, y + 2), (x + 1, y - 1)):
                if 0 <= i < m.campo.ancho and m.campo.y0 <= j <= m.campo.y1 and (i, j) not in ocupadas:
                    prendidas += int(self._encender((i, j), t))
            if prendidas:
                if self.t_incendio < 0:
                    self.t_incendio = t
                self.t_fuego_extinto = -1
            hecho.update(aplicado=rid is not None, x=x, y=y, id=rid, fuego=prendidas)
        elif tipo in ("falla", "explosion"):
            nombre = m.falla_externa(ev.get("tractor"), t, destruido=(tipo == "explosion"), quien=quien)
            if nombre and tipo == "explosion":
                tr = m.tractor(nombre)
                for v in m.campo.vecinos[tr.pos]:
                    if v not in ocupadas and m.campo.y0 <= v[1] <= m.campo.y1:
                        self._encender(v, t)
                if self.t_incendio < 0:
                    self.t_incendio = t
                self.t_fuego_extinto = -1
            hecho.update(aplicado=bool(nombre), tractor=nombre or ev.get("tractor"),
                         motivo="" if nombre else getattr(m, "motivo_falla_externa", ""))
        if registrar:
            self.inyectados.append(hecho)
        return hecho

    # ------------------------------------------------------------------ consultas
    def ardiendo(self, c):
        return c in self.fuego

    def perdidas(self):
        """Celdas de trabajo que ya no se pueden sembrar (quemadas u ocupadas por el obstáculo nuevo)."""
        return (self.quemadas | self.celdas_obstaculo) if self.activo else set()

    def exportar(self):
        """Datos para la vista 2D — `t_quemado`, `t_fin_fuego`, origen y obstáculos nuevos."""
        campo = self.m.campo
        return {
            "t_quemado": campo.t_quemado.copy(),
            "t_fin_fuego": self.t_fin_fuego.copy(),
            "apagadas": sorted([list(c) for c in self.apagadas]),
            "origen_incendio": list(self.origen) if self.origen and self.t_incendio >= 0 else None,
            "t_incendio": self.t_incendio,
            "t_fuego_extinto": self.t_fuego_extinto,
            "obstaculos_nuevos": [list(o) for o in campo.obstaculos_nuevos],
            "rocas": [{"id": r["id"], "celdas": [list(c) for c in r["celdas"]], "t": r["t"], "origen": r["origen"]}
                      for r in self.rocas],
            "rocas_quitadas": sorted([list(c) for c in self.quitadas]),
            "inyectados": list(self.inyectados),
        }
