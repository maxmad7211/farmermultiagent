"""Q-learning de M3 (tabular): los tractores y el coordinador aprenden cómo reaccionar a lo que les pasa.

Decisiones que se aprenden (una tabla Q por decisión; todos los tractores comparten la suya):

- ``hilera`` (tractor): algo le estorba la siguiente celda de su hilera (el fuego o su zona prohibida, los restos
  de una avioneta que van a quitar) -> ``esperar`` a que se despeje, ``rodear`` (sigue con el resto de la hilera y regresa
  después) o ``soltar`` la hilera para que la tome otro.
- ``paso`` (tractor): un vehículo de emergencia (la pipa, la grúa o un remolque) viene por donde está
  -> ``seguir`` con lo suyo o ``ceder`` (quitarse del camino).
- ``pipas`` (coordinador): cuando la regla manda pipa (al confirmar el incendio o si crece más de lo esperado)
  -> ``una_mas`` o ``todas`` (una por cada tractor libre). ``nada`` queda en la tabla pero ya no se ofrece.
- ``implemento`` (coordinador): ya no queda ningún tractor de una labor (explotaron) y el que queda de la otra
  todavía tiene trabajo suyo -> ``esperar`` a que lo termine o ``cambiar`` ya de implemento en la estación. Si
  no le queda trabajo suyo, cambia siempre (no hay nada que decidir).

Las rocas ya no se deciden: están desde el inicio, nadie las quita y los tractores planean sus hileras alrededor.

Es Q-learning de semi-Markov: cada decisión acumula la recompensa descontada de los pasos que siguen hasta la
siguiente decisión del mismo agente (o hasta que termina su efecto) y se actualiza con
``Q(s,a) += alfa * (R + gamma^k * V(s') - Q(s,a))``. Las tablas nuevas ("v2", ver `V2`) promedian sin olvidar,
saben qué tanto varía cada valor y solo se apartan de la regla cuando lo aprendido es mejor con confianza; V(s') es
el valor de lo que de verdad harían. Las de antes ("v1") siguen funcionando igual: alfa mínimo 0.05, la acción de
mayor Q y V(s') = max Q(s',·).

Al entrenar, además, cada decisión recibe el **premio final** de su partida: cuántas celdas más sembró que las reglas
en la misma corrida (misma semilla) menos lo que tardó de más (`premio_final`). Las decisiones de los tractores pagan
también las celdas que se queman cerca de ellos (`R_QUEMADA_CERCA`).

Las reglas de seguridad de la propuesta no se aprenden: cada decisión solo escoge entre acciones seguras
(máscara) y la capa reactiva del modelo sigue frenando cualquier entrada peligrosa. Un estado que la tabla
nunca vio usa la regla de siempre del M3.

Uso::

    python -m siembra.aprendizaje entrenar --episodios 3000          # escribe config/q_m3.json
    python -m siembra.aprendizaje evaluar --semillas 10              # M3 con reglas contra M3 con Q
"""

import argparse
import json
import random
import sys
import time
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
TABLA_DEFECTO = RAIZ / "config" / "q_m3.json"

ACCIONES = {
    "hilera": ("esperar", "rodear", "soltar"),
    "paso": ("seguir", "ceder"),
    "pipas": ("nada", "una_mas", "todas"),
    "implemento": ("esperar", "cambiar"),
}
# (Hasta el 30/11 había una decisión "rocas": rodear o quitar una roca nueva. Las rocas ya no se quitan; las tablas
# viejas se cargan igual y esa parte se ignora.)
QUIEN = {"hilera": "tractores", "paso": "tractores", "pipas": "coordinador", "implemento": "coordinador"}
DESCRIPCION = {
    "hilera": "algo le estorba la siguiente celda de su hilera",
    "paso": "un vehículo de emergencia viene por donde está",
    "pipas": "cuántas pipas manda a un incendio",
    "implemento": "ya no queda nadie de una labor: si un tractor de la otra cambia de implemento ya",
}
# Pasos máximos que una decisión sigue acumulando recompensa si el agente no vuelve a decidir (tablas "v1")
HORIZONTE = {"hilera": 60, "paso": 25, "pipas": 60, "implemento": 200}

# Cómo aprende la tabla (meta["metodo"]):
# - "v1" (las tablas de antes, que no dicen su método): alfa con mínimo de 0.05 (en la práctica solo "recuerda" las
#   últimas ~20 veces), escoge la acción de mayor Q aunque la diferencia sea ruido y el futuro es el máximo Q del
#   siguiente estado (con ruido, el máximo sobrestima). Entrenar más ya no la mejoraba (docs/m3_qlearning.md).
# - "v2": promedia sin olvidar (alfa = 1/n^omega, sin mínimo) y lleva la varianza de cada valor; solo se aparta de la
#   regla cuando la acción aprendida es mejor con confianza (la diferencia menos `z` errores estándar sigue a favor, y
#   las dos se probaron al menos `n_min` veces); el futuro es el valor de lo que de verdad haría en el siguiente estado.
#   Ve más lejos: gamma por paso y horizontes de la tabla (las del coordinador acumulan hasta que se apaga el fuego).
V2 = {"gamma": 0.99, "z": 1.0, "n_min": 20, "omega": 0.7,
      "horizontes": {"hilera": 60, "paso": 25, "pipas": 400, "implemento": 400}}

# Partida como las del juego (servidor/agentes.py, AgenteCoordinador): 80 ha, de 1 a 12 rocas fijas desde el inicio,
# eventos al azar y el fuego del juego. Se entrena y se evalúa también con esto; una prueba revisa que siga igual que
# en el servidor. Las rocas ya no salen al azar. En cada paso sale un evento con probabilidad 1/2200 (pedido del
# usuario el 30/11; antes 1/890). Las tablas hasta el 30/11 se entrenaron y evaluaron con 1/890.
JUEGO = {"campo.hectareas": 80, "eventos.azar.activo": True, "eventos.azar.cada_pasos": 2200,
         "eventos.azar.peso_incendio": 0.20, "eventos.azar.peso_avioneta": 0.09,
         "eventos.azar.peso_falla": 0.10, "eventos.azar.peso_explosion": 0.06, "eventos.rocas.activo": True,
         "eventos.incendio.prob_propagacion": 0.015}

# Recompensas (en "celdas de trabajo"): una celda trabajada vale +1; un paso sin trabajar cuesta un poco;
# una celda quemada o perdida cuesta 1; un tractor ocupado en una emergencia deja de sembrar.
R_PASO = -0.1               # cada paso de un tractor (trabajar una celda le suma +1)
R_ESTORBO_EMERGENCIA = -1.0  # cada paso que un vehículo de emergencia no avanza porque el tractor le tapa
R_QUEMADA = -1.0            # cada celda nueva que alcanza el fuego (para el coordinador)
R_TRACTOR_EMERGENCIA = -0.3  # cada paso de un tractor dedicado a una emergencia (deja de sembrar)
R_QUEMADA_CERCA = -1.0      # cada celda nueva que alcanza el fuego a RADIO_QUEMADA_CERCA celdas o menos del tractor
RADIO_QUEMADA_CERCA = 5     # (50 m): las decisiones de los tractores también pagan el fuego que tienen cerca
# Premio al final de la partida (al entrenar): celdas sembradas de más que las reglas en la misma corrida, menos el
# tiempo de más (cada paso de más cuesta R_PASO por tractor, como en el resto de la recompensa). Lo recibe cada
# decisión de la partida. En el juego no hay contra qué comparar, así que ahí vale 0 (deja la tabla como está).
PREMIO_FINAL = 1.0


def _cubeta(v, cortes):
    """Índice de la cubeta de v: cortes = límites superiores (incluidos) de cada cubeta, en orden."""
    for i, c in enumerate(cortes):
        if v <= c:
            return i
    return len(cortes)


def estado_hilera(causa, apagando, tam_fuego, tramo, despues, espera):
    return "h|{}|{}|f{}|t{}|d{}|e{}".format(
        causa, int(bool(apagando)), _cubeta(tam_fuego, (0, 10, 40)), _cubeta(tramo, (3, 10)),
        _cubeta(despues, (0, 10)), _cubeta(espera, (5, 20, 60)))


def estado_paso(tipo_emergencia, dist, salidas, bloqueado, modo):
    return "p|{}|d{}|s{}|b{}|{}".format(tipo_emergencia, _cubeta(dist, (1, 2)), _cubeta(salidas, (0, 1)),
                                        int(bool(bloqueado)), modo)


def estado_pipas(tam, crecimiento, en_mision, libres, lejania):
    return "f|t{}|c{}|m{}|l{}|d{}".format(
        _cubeta(tam, (5, 20, 60, 150)), _cubeta(crecimiento, (1.0, 1.5)), min(int(en_mision), 3),
        min(int(libres), 3), _cubeta(lejania, (30, 60)))


def estado_implemento(falta, n_otro, disponible, restante):
    """falta: la labor que se quedó sin tractores; n_otro: tractores que quedan de la otra; disponible: celdas
    que la otra labor puede trabajar ahorita; restante: celdas que le faltan a la labor sin tractores."""
    return "i|{}|n{}|d{}|r{}".format(falta[:4], min(int(n_otro), 3), _cubeta(disponible, (30, 150)),
                                     _cubeta(restante, (50, 300)))


# ============================================================================ tabla Q
class TablaQ:
    """Valores Q por decisión: {decision: {estado: [Q por acción]}}, cuántas veces se probó cada acción y (tablas
    "v2") el promedio de los cuadrados de lo que se observó, para saber qué tanto varía cada valor."""

    def __init__(self, q=None, n=None, meta=None, m2=None):
        self.q = {d: dict((q or {}).get(d, {})) for d in ACCIONES}
        self.n = {d: dict((n or {}).get(d, {})) for d in ACCIONES}
        self.m2 = {d: dict((m2 or {}).get(d, {})) for d in ACCIONES}
        self.meta = dict(meta or {})
        self.meta.setdefault("metodo", "v2")   # una tabla nueva aprende con "v2"; las de disco sin método son "v1"

    @property
    def metodo(self):
        return self.meta.get("metodo", "v2")

    def _p(self, k):
        v = self.meta.get(k)
        return V2[k] if v is None else v

    def gamma(self):
        return float(self.meta.get("gamma", 0.97)) if self.metodo == "v1" else float(self._p("gamma"))

    def horizonte(self, decision):
        if self.metodo == "v1":
            return HORIZONTE[decision]
        return int((self.meta.get("horizontes") or {}).get(decision, V2["horizontes"][decision]))

    def estado_dict(self):
        """Lo que necesita un proceso de entrenamiento para usar la tabla."""
        return {"q": self.q, "n": self.n, "m2": self.m2, "meta": self.meta}

    @classmethod
    def desde_dict(cls, d):
        return cls(d["q"], d["n"], d.get("meta"), d.get("m2"))

    def valores(self, decision, estado):
        return self.q[decision].get(estado)

    def visitas(self, decision, estado):
        return self.n[decision].get(estado)

    def conocido(self, decision, estado, accion=None):
        v = self.n[decision].get(estado)
        if v is None:
            return False
        return sum(v) > 0 if accion is None else v[accion] > 0

    def mejor(self, decision, estado, permitidas):
        """Acción con mayor Q entre las permitidas que ya se probaron (None si ninguna se probó)."""
        q, n = self.q[decision].get(estado), self.n[decision].get(estado)
        if q is None:
            return None
        probadas = [a for a in permitidas if n[a] > 0]
        if not probadas:
            return None
        return max(probadas, key=lambda a: (q[a], -a))

    def max_q(self, decision, estado, permitidas):
        q, n = self.q[decision].get(estado), self.n[decision].get(estado)
        if q is None:
            return 0.0
        probadas = [q[a] for a in permitidas if n[a] > 0]
        return max(probadas) if probadas else 0.0

    def actualizar(self, decision, s, a, objetivo):
        k = len(ACCIONES[decision])
        q = self.q[decision].setdefault(s, [0.0] * k)
        n = self.n[decision].setdefault(s, [0] * k)
        n[a] += 1
        if self.metodo == "v1":
            alfa = max(0.05, 1.0 / n[a] ** 0.7)
            q[a] += alfa * (objetivo - q[a])
            return
        alfa = 1.0 / n[a] ** float(self._p("omega"))
        m2 = self.m2[decision].setdefault(s, [0.0] * k)
        q[a] += alfa * (objetivo - q[a])
        m2[a] += alfa * (objetivo * objetivo - m2[a])

    # ------------------------------------------------------------------ v2: escoger con confianza
    def _n_efectivo(self, n):
        """Cuántas observaciones "valen" en el promedio con alfa = 1/n^omega (las viejas pesan un poco menos)."""
        alfa = 1.0 / n ** float(self._p("omega"))
        return max(1.0, min(float(n), (2.0 - alfa) / alfa))

    def _varianza(self, decision, estado, a):
        m2 = self.m2[decision].get(estado)
        if m2 is None:
            return 0.0
        q = self.q[decision][estado][a]
        return max(0.0, m2[a] - q * q)

    def elegir(self, decision, estado, permitidas, regla):
        """Acción que se usa en `estado` y si salió de la tabla (True) o de la regla (False). "v1": la de mayor Q entre
        las probadas. "v2": la regla, salvo que otra acción sea mejor con confianza (z errores estándar)."""
        if self.metodo == "v1":
            a = self.mejor(decision, estado, permitidas)
            return (regla, False) if a is None else (a, True)
        q, n = self.q[decision].get(estado), self.n[decision].get(estado)
        n_min = int(self._p("n_min"))
        if q is None or n[regla] < n_min:
            return regla, False
        z = float(self._p("z"))
        var_r = self._varianza(decision, estado, regla) / self._n_efectivo(n[regla])
        mejor, margen, comparo = regla, 0.0, False
        for a in permitidas:
            if a == regla or n[a] < n_min:
                continue
            comparo = True
            ee = (self._varianza(decision, estado, a) / self._n_efectivo(n[a]) + var_r) ** 0.5
            m = q[a] - q[regla] - z * ee
            if m > margen:
                mejor, margen = a, m
        return mejor, comparo

    def valor_politica(self, decision, estado, permitidas, regla):
        """Q de la acción que de verdad se usaría en `estado` (0 si nunca se probó)."""
        q, n = self.q[decision].get(estado), self.n[decision].get(estado)
        if q is None:
            return 0.0
        permitidas = sorted(set(permitidas))
        if regla not in permitidas:
            regla = permitidas[0]
        a, _ = self.elegir(decision, estado, permitidas, regla)
        return q[a] if n[a] > 0 else 0.0

    def copia(self):
        return TablaQ({d: {s: list(v) for s, v in t.items()} for d, t in self.q.items()},
                      {d: {s: list(v) for s, v in t.items()} for d, t in self.n.items()}, self.meta,
                      {d: {s: list(v) for s, v in t.items()} for d, t in self.m2.items()})

    # ------------------------------------------------------------------ disco
    def a_dict(self):
        d = {"acciones": {d: list(a) for d, a in ACCIONES.items()}, "meta": self.meta,
             "q": {d: {s: [round(x, 5) for x in v] for s, v in sorted(t.items())} for d, t in self.q.items()},
             "n": {d: dict(sorted(t.items())) for d, t in self.n.items()}}
        if self.metodo != "v1":
            d["m2"] = {d: {s: [round(x, 4) for x in v] for s, v in sorted(t.items())} for d, t in self.m2.items()}
        return d

    def guardar(self, ruta):
        ruta = Path(ruta)
        ruta.parent.mkdir(parents=True, exist_ok=True)
        tmp = ruta.with_suffix(ruta.suffix + ".tmp")
        tmp.write_text(json.dumps(self.a_dict(), ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(ruta)

    @classmethod
    def cargar(cls, ruta):
        ruta = Path(ruta)
        if not ruta.exists():
            return cls()
        d = json.loads(ruta.read_text(encoding="utf-8"))
        for dec, acc in (d.get("acciones") or {}).items():
            if dec in ACCIONES and tuple(acc) != ACCIONES[dec]:
                raise ValueError(f"la tabla {ruta} tiene otras acciones para {dec}: {acc}")
        meta = dict(d.get("meta") or {})
        meta.setdefault("metodo", "v1")   # las tablas de antes no decían su método
        return cls(d.get("q"), d.get("n"), meta, d.get("m2"))


_CACHE = {}
_EN_JUEGO = {}


def tabla_en_juego(ruta_guardar, ruta_base):
    """Tabla que sigue aprendiendo jugando (modo "aprender" con `guardar`): la última guardada o, la primera vez,
    una copia de la entrenada. Es la misma para todas las corridas del proceso (lo aprendido se acumula)."""
    clave = str(Path(ruta_guardar).resolve())
    if clave not in _EN_JUEGO:
        guardada = Path(ruta_guardar)
        base = tabla_de_disco(ruta_base)
        tabla = TablaQ.cargar(guardada) if guardada.exists() else None
        if tabla is not None and _firma(tabla) != _firma(base):
            # Se cambió la tabla entrenada: el juego empieza de la nueva (lo que aprendió con la otra queda aparte)
            try:
                guardada.replace(guardada.with_name(guardada.stem + "_anterior" + guardada.suffix))
            except OSError:
                pass
            tabla = None
        _EN_JUEGO[clave] = tabla if tabla is not None else base.copia()
    return _EN_JUEGO[clave]


def _firma(tabla):
    """De qué tabla entrenada viene (la del juego guarda la misma meta que la entrenada de la que partió)."""
    m = tabla.meta
    return m.get("metodo"), m.get("episodios"), m.get("entrenada")


def tabla_de_disco(ruta):
    """Tabla Q leída una sola vez por proceso (se vuelve a leer si el archivo cambió)."""
    ruta = Path(ruta)
    clave = str(ruta.resolve())
    marca = ruta.stat().st_mtime_ns if ruta.exists() else 0
    en_cache = _CACHE.get(clave)
    if en_cache is None or en_cache[0] != marca:
        en_cache = (marca, TablaQ.cargar(ruta))
        _CACHE[clave] = en_cache
    return en_cache[1]


# ============================================================================ aprendiz (uno por corrida)
class Aprendiz:
    """Toma las decisiones aprendidas durante una corrida y lleva la recompensa de cada una.

    modo:
      - ``usar``: la mejor acción conocida (sin explorar); un estado que nunca vio usa la regla.
      - ``explorar``: épsilon-greedy y guarda las transiciones (el entrenador actualiza la tabla después).
      - ``aprender``: épsilon-greedy y actualiza la tabla en el momento (aprendizaje en línea).

    Una tabla de despliegues pareados (`siembra/despliegues.py`, `meta.metodo = "despliegues"`) guarda diferencias de
    puntaje medidas con copias de la partida, no recompensas por paso: con ella ``aprender`` juega como ``usar`` (ni
    explora ni la mueve), para no mezclarle otra cosa.
    """

    def __init__(self, tabla, modo="usar", epsilon=0.0, gamma=None, semilla=0, decisiones=None):
        self.tabla = tabla
        # decisiones que se toman con Q-learning; las demás, con la regla del M3 (no se registran)
        self.activas = set(decisiones if decisiones is not None else ACCIONES)
        self.modo = "usar" if modo == "aprender" and tabla.meta.get("metodo") == "despliegues" else modo
        self.epsilon = float(epsilon)
        # gamma y horizontes son de la tabla (v1: 0.97 y HORIZONTE; v2: los de su meta)
        self.gamma = float(gamma) if gamma is not None else tabla.gamma()
        self.horizonte = {d: tabla.horizonte(d) for d in ACCIONES}
        self.rng = random.Random(semilla * 104729 + 17)   # propio: no toca los números del modelo
        self.pendientes = {}     # (agente, clave) -> decisión abierta
        self.transiciones = []   # (decision, s, a, R, descuento, s2, permitidas2, terminal, regla2)
        self.decisiones = []     # para el registro y para Unity: dicts con t, agente, decision, accion...
        self.cuenta = {d: [0] * len(a) for d, a in ACCIONES.items()}
        self.origen = {"aprendido": 0, "regla": 0, "explora": 0}
        self.distintas = 0       # decisiones (sin explorar) en las que la tabla escogió algo distinto de la regla

    # ------------------------------------------------------------------ decidir
    def decidir(self, t, agente, decision, estado, permitidas, regla, clave=None, texto=""):
        """Escoge una acción (índice) entre las permitidas. `regla` es la acción del M3 sin aprendizaje."""
        clave = clave or decision
        permitidas = sorted(set(permitidas))
        if regla not in permitidas:
            regla = permitidas[0]
        if decision not in self.activas:
            return regla
        self._cerrar(agente, clave, estado, permitidas, terminal=False, regla=regla)
        explora = self.modo in ("explorar", "aprender") and self.rng.random() < self.epsilon
        if explora:
            a, origen = self.rng.choice(permitidas), "explora"
        else:
            a, de_tabla = self.tabla.elegir(decision, estado, permitidas, regla)
            origen = "aprendido" if de_tabla else "regla"
        self.origen[origen] += 1
        self.distintas += int(origen == "aprendido" and a != regla)
        self.cuenta[decision][a] += 1
        self.pendientes[(agente, clave)] = {"decision": decision, "s": estado, "a": a, "R": 0.0, "k": 0,
                                            "t0": int(t)}
        q = self.tabla.valores(decision, estado)
        self.decisiones.append({"t": int(t), "agente": agente, "decision": decision, "estado": estado,
                                "accion": ACCIONES[decision][a], "regla": ACCIONES[decision][regla],
                                "origen": origen, "q": [round(x, 3) for x in q] if q else None,
                                "permitidas": [ACCIONES[decision][i] for i in permitidas], "texto": texto})
        return a

    def recompensa(self, agente, r, clave=None):
        """Suma la recompensa de un paso a las decisiones abiertas del agente (o solo a la de `clave`)."""
        for (ag, cl), p in list(self.pendientes.items()):
            if ag != agente or (clave is not None and cl != clave):
                continue
            p["R"] += (self.gamma ** p["k"]) * r
            p["k"] += 1
            if p["k"] >= self.horizonte[p["decision"]]:
                self._cerrar(ag, cl, None, None, terminal=True)

    def terminar(self, agente, clave):
        """La decisión ya surtió todo su efecto (por ejemplo, se apagó el fuego o se quitó la roca)."""
        self._cerrar(agente, clave, None, None, terminal=True)

    def fin_episodio(self):
        for ag, cl in list(self.pendientes):
            self._cerrar(ag, cl, None, None, terminal=True)

    def _cerrar(self, agente, clave, s2, permitidas2, terminal, regla=None):
        p = self.pendientes.pop((agente, clave), None)
        if p is None:
            return
        desc = self.gamma ** p["k"]
        tr = (p["decision"], p["s"], p["a"], p["R"], desc, s2, permitidas2, terminal, regla)
        if self.modo == "explorar":
            self.transiciones.append(tr)
        elif self.modo == "aprender":
            aplicar_transicion(self.tabla, tr)

    # ------------------------------------------------------------------ resumen
    def resumen(self):
        out = {"q_decisiones": len(self.decisiones),
               "q_aprendidas": self.origen["aprendido"], "q_por_regla": self.origen["regla"],
               "q_exploradas": self.origen["explora"], "q_distintas_regla": self.distintas}
        for d, acc in ACCIONES.items():
            for i, a in enumerate(acc):
                out[f"q_{d}_{a}"] = self.cuenta[d][i]
        return out


def aplicar_transicion(tabla, tr):
    """v1: el futuro es el mayor Q del siguiente estado. v2: el Q de lo que de verdad haría ahí (con la regla del
    siguiente estado y la misma confianza con la que decide), que no sobrestima por el ruido."""
    decision, s, a, R, desc, s2, perm2, terminal = tr[:8]
    regla2 = tr[8] if len(tr) > 8 else None
    perm2 = list(perm2) if perm2 else list(range(len(ACCIONES[decision])))
    if terminal or s2 is None:
        futuro = 0.0
    elif tabla.metodo == "v1" or regla2 is None:
        futuro = tabla.max_q(decision, s2, perm2)
    else:
        futuro = tabla.valor_politica(decision, s2, perm2, regla2)
    tabla.actualizar(decision, s, a, R + desc * futuro)


# ============================================================================ entrenamiento
def _episodio_aleatorio(rng):
    """Configuración de un episodio de entrenamiento: tamaño, flota y eventos al azar."""
    ha = rng.choices((5, 10, 20, 40, 80), weights=(2, 3, 3, 3, 3))[0]
    n = rng.choice((2, 3, 4))
    if rng.random() < 0.2:
        # Como una partida del juego
        return {**JUEGO, "flota.n_tractores": n, "mecanismo": "M3", "semilla": rng.randrange(1_000_000)}
    cambios = {"campo.hectareas": ha, "flota.n_tractores": n, "mecanismo": "M3",
               "semilla": rng.randrange(1_000_000),
               "comunicacion.perdida_mensajes": rng.choice((0.0, 0.0, 0.1)),
               "coordinador.tasa_reporte_falso": rng.choice((0.0, 0.0, 0.003))}
    if rng.random() < 0.8:
        cambios["eventos.incendio.activo"] = True
        cambios["eventos.incendio.cobertura_disparo"] = round(rng.uniform(0.05, 0.7), 3)
    if rng.random() < 0.6:
        cambios["eventos.rocas.activo"] = True   # de 1 a 12 rocas fijas desde el inicio
    if rng.random() < 0.3:
        cambios["eventos.obstaculo_nuevo.activo"] = True
    if rng.random() < 0.4:
        cambios["falla.activa"] = True
        cambios["falla.cobertura_disparo"] = round(rng.uniform(0.2, 0.8), 3)
    if rng.random() < 0.35:
        # Eventos al azar como en el juego (incendios, avionetas, fallas y explosiones; ya sin rocas, así que el
        # doble de pasos entre uno y otro para que salgan igual de seguido que antes)
        cambios["eventos.azar.activo"] = True
        cambios["eventos.azar.cada_pasos"] = rng.choice((240, 440, 700))
        if rng.random() < 0.3:
            cambios["eventos.azar.peso_explosion"] = 0.35   # más tractores perdidos: practica el cambio de implemento
    return cambios


def premio_final(con_q, con_reglas, n_tractores):
    """Premio al final de la partida: celdas sembradas de más que las reglas en la misma corrida, menos el tiempo de
    más (cada paso de más cuesta R_PASO por tractor). `con_q` y `con_reglas` son los resúmenes de las dos corridas."""
    return PREMIO_FINAL * ((con_q["n_sembradas"] - con_reglas["n_sembradas"])
                           + R_PASO * n_tractores * (con_q["T_pasos"] - con_reglas["T_pasos"]))


def con_premio_final(transiciones, premio):
    """Le suma el premio final a cada decisión de la partida, sin contarlo dos veces: la que se cierra sin futuro lo
    recibe entero y la que sigue con otra decisión, solo (1 - descuento) — el resto le llega por el valor de la
    siguiente, que también lo trae. Así cada Q aprende E[premio | estado, acción] además de sus pasos."""
    out = []
    for tr in transiciones:
        tr = list(tr)
        tr[3] += premio if tr[7] else premio * (1.0 - tr[4])
        out.append(tuple(tr))
    return out


def _correr_episodio(args):
    """Corre un episodio con la tabla `q_dict` (épsilon-greedy) y devuelve sus transiciones, ya con el premio final
    (la misma corrida con las reglas, sin aprender, da contra qué comparar)."""
    cambios, q_dict, epsilon = args
    from .config import aplicar, cargar_config
    from .modelo import simular
    tabla = TablaQ.desde_dict(q_dict)
    extra = {"aprendizaje.decisiones": list(ACCIONES)} if tabla.metodo != "v1" else {}   # v2 practica las cinco
    cfg = aplicar(cargar_config(), {**cambios, "aprendizaje.activo": True, "aprendizaje.modo": "explorar",
                                    "aprendizaje.epsilon": epsilon, **extra})
    inicio = time.perf_counter()
    res = simular(cfg, tabla_q=tabla, devolver_aprendiz=True)
    r = res["resumen"]
    ap = res["_aprendiz"]
    transiciones, premio = ap.transiciones, 0.0
    if PREMIO_FINAL:
        reglas = simular(aplicar(cargar_config(), {**cambios, "aprendizaje.activo": False}))["resumen"]
        premio = premio_final(r, reglas, cfg["flota"]["n_tractores"])
        transiciones = con_premio_final(transiciones, premio)
    ret = sum(t[3] for t in transiciones)
    return {"transiciones": transiciones, "cambios": cambios,
            "metricas": {"premio_final": premio,
                         "area_quemada_ha": r.get("area_quemada_ha", 0.0), "cobertura": r["cobertura"],
                         "T_h": r["T_h"], "estancado": bool(r["estancado"]), "retorno": ret,
                         "decisiones": len(ap.decisiones), "seg": time.perf_counter() - inicio,
                         "colisiones": r["colisiones"], "entradas_prohibidas": r.get("entradas_prohibidas", 0),
                         "entradas_fuego": r.get("entradas_fuego", 0)}}


# Banco fijo para la curva de aprendizaje: la tabla se evalúa sin explorar (y las reglas una vez) en estas corridas
BANCO = ([{"campo.hectareas": 20, "eventos.incendio.activo": True, "flota.n_tractores": n, "semilla": 8000 + s}
          for n in (2, 3, 4) for s in range(3)]
         + [{"campo.hectareas": 40, "eventos.incendio.activo": True, "flota.n_tractores": n, "semilla": 8100 + n}
            for n in (2, 3, 4)]
         + [{"campo.hectareas": 20, "eventos.incendio.activo": True, "eventos.rocas.activo": True, "falla.activa": True,
             "comunicacion.perdida_mensajes": 0.1, "flota.n_tractores": n, "semilla": 8200 + n} for n in (2, 3, 4)]
         + [{"campo.hectareas": 20, "eventos.azar.activo": True, "eventos.azar.peso_explosion": 0.35,
             "flota.n_tractores": n, "semilla": 8300 + n} for n in (2, 3, 4)])


def _correr_banco(args):
    """Una corrida del banco: con la tabla (modo usar) o con las reglas (q_dict None)."""
    cambios, q_dict = args
    from .config import aplicar, cargar_config
    from .modelo import simular
    c = {**cambios, "mecanismo": "M3"}
    if q_dict is not None:
        c.update({"aprendizaje.activo": True, "aprendizaje.modo": "usar"})
    cfg = aplicar(cargar_config(), c)
    r = simular(cfg, tabla_q=TablaQ.desde_dict(q_dict) if q_dict is not None else None)["resumen"]
    return {"area_quemada_ha": r["area_quemada_ha"], "cobertura": r["cobertura"], "T_h": r["T_h"],
            "estorbos_emergencia": r["estorbos_emergencia"], "costo_ha": r.get("costo_ha", 0.0)}


def entrenar(episodios=3000, nucleos=None, semilla=0, salida=TABLA_DEFECTO, eps0=0.35, eps1=0.05,
             bloque=None, tabla=None, verbose=True, curva=None, evaluar_cada=0, meta=None, guardar_cada=0):
    """Entrena la tabla con episodios al azar en paralelo (cada bloque usa la tabla del bloque anterior).

    Con `evaluar_cada` > 0, cada tantos episodios evalúa la tabla sin explorar en el banco fijo `BANCO` (y las
    reglas una vez, al principio) y lo escribe junto a la curva como `<curva>_banco.csv`: esa es la curva de
    aprendizaje que se puede comparar (el retorno de los episodios depende de qué campo tocó al azar).

    Una tabla nueva aprende con "v2"; `meta` cambia sus parámetros (gamma, horizontes, z, n_min, omega). Con
    `guardar_cada` > 0 guarda además una copia cada tantos episodios (`<salida>_ep<n>.json`) para escoger después
    la mejor con corridas aparte."""
    from concurrent.futures import ProcessPoolExecutor
    import os
    nucleos = nucleos or max(1, (os.cpu_count() or 2) - 1)
    bloque = bloque or nucleos * 2
    rng = random.Random(semilla)
    tabla = tabla or TablaQ(meta=meta)
    base_episodios = int(tabla.meta.get("episodios", 0) or 0)
    siguiente_copia = guardar_cada
    filas = []
    banco = []
    hechos = 0
    inicio = time.perf_counter()

    def evaluar_banco(ex, episodio, q_dict, nombre):
        res = list(ex.map(_correr_banco, [(c, q_dict) for c in BANCO]))
        fila = {"episodio": episodio, "politica": nombre}
        for k in res[0]:
            fila[k] = sum(r[k] for r in res) / len(res)
        banco.append(fila)
        if verbose:
            print(f"[banco] {nombre} episodio {episodio}: quemado {fila['area_quemada_ha']:.2f} ha, "
                  f"cobertura {fila['cobertura']:.3f}, estorbos {fila['estorbos_emergencia']:.2f}", flush=True)

    def sellar(n):
        tabla.meta.update({"episodios": base_episodios + n, "semilla": semilla,
                           "entrenada": time.strftime("%Y-%m-%d %H:%M"), "gamma": tabla.gamma(),
                           "recompensas": {"paso": R_PASO, "estorbo_emergencia": R_ESTORBO_EMERGENCIA,
                                           "quemada": R_QUEMADA, "tractor_emergencia": R_TRACTOR_EMERGENCIA,
                                           "quemada_cerca": R_QUEMADA_CERCA, "radio_quemada_cerca": RADIO_QUEMADA_CERCA,
                                           "premio_final": PREMIO_FINAL}})
        if tabla.metodo != "v1":
            tabla.meta["horizontes"] = {d: tabla.horizonte(d) for d in ACCIONES}
            for k_ in ("z", "n_min", "omega"):
                tabla.meta[k_] = tabla._p(k_)

    with ProcessPoolExecutor(max_workers=nucleos) as ex:
        if evaluar_cada:
            evaluar_banco(ex, 0, None, "reglas")
            evaluar_banco(ex, 0, tabla.estado_dict(), "q")
        siguiente_banco = evaluar_cada
        while hechos < episodios:
            k = min(bloque, episodios - hechos)
            frac = hechos / max(1, episodios - 1)
            eps = eps0 + (eps1 - eps0) * frac
            q_dict = tabla.estado_dict()
            tareas = [(_episodio_aleatorio(rng), q_dict, eps) for _ in range(k)]
            for res in ex.map(_correr_episodio, tareas):
                for tr in res["transiciones"]:
                    aplicar_transicion(tabla, tr)
                hechos += 1
                filas.append({"episodio": hechos, "epsilon": round(eps, 4), **res["metricas"],
                              "hectareas": res["cambios"]["campo.hectareas"],
                              "n_tractores": res["cambios"]["flota.n_tractores"],
                              "incendio": bool(res["cambios"].get("eventos.incendio.activo")),
                              "rocas": bool(res["cambios"].get("eventos.rocas.activo"))})
            if evaluar_cada and (hechos >= siguiente_banco or hechos == episodios):
                evaluar_banco(ex, hechos, tabla.estado_dict(), "q")
                siguiente_banco += evaluar_cada
            if guardar_cada and salida and hechos >= siguiente_copia:
                sellar(hechos)
                ruta = Path(salida)
                tabla.guardar(ruta.with_name(f"{ruta.stem}_ep{base_episodios + hechos}{ruta.suffix}"))
                siguiente_copia += guardar_cada
            if verbose:
                ult = filas[-k:]
                print(f"[q] {hechos}/{episodios} eps={eps:.3f} | retorno medio {sum(f['retorno'] for f in ult) / k:8.1f}"
                      f" | premio final {sum(f['premio_final'] for f in ult) / k:+7.1f}"
                      f" | quemado {sum(f['area_quemada_ha'] for f in ult) / k:6.2f} ha"
                      f" | estados {sum(len(t) for t in tabla.q.values())}"
                      f" | {time.perf_counter() - inicio:5.0f} s", flush=True)
    sellar(hechos)
    if salida:
        tabla.guardar(salida)
    if curva:
        import pandas as pd
        Path(curva).parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(filas).to_csv(curva, index=False)
        if banco:
            pd.DataFrame(banco).to_csv(Path(curva).with_name(Path(curva).stem + "_banco.csv"), index=False)
    return tabla, filas


# ============================================================================ evaluación
def _evaluar_uno(args):
    cambios, usar_q, ruta = args[:3]
    extra = args[3] if len(args) > 3 and usar_q else {}
    from .config import aplicar, cargar_config
    from .modelo import simular
    cfg = aplicar(cargar_config(), {**cambios, "aprendizaje.activo": bool(usar_q), "aprendizaje.modo": "usar",
                                    "aprendizaje.tabla": str(ruta), **(extra or {})})
    r = simular(cfg)["resumen"]
    return {**{k: v for k, v in cambios.items() if not k.startswith("mecanismo")}, "q": bool(usar_q),
            **{k: r.get(k) for k in ("area_quemada_ha", "area_perdida_ha", "cobertura", "T_h", "estancado",
                                     "colisiones", "intercambios", "entradas_prohibidas", "entradas_fuego",
                                     "reales_descartados", "reasignadas_ya_hechas", "W_espera_h", "q_decisiones",
                                     "q_aprendidas", "q_por_regla", "q_distintas_regla", "rocas_quitadas",
                                     "celdas_rocas", "estorbos_emergencia", "costo_ha", "n_sembradas", "T_pasos")}}


ESCENARIOS_EVAL = {
    "incendio_20ha": {"campo.hectareas": 20, "eventos.incendio.activo": True},
    "incendio_80ha": {"campo.hectareas": 80, "eventos.incendio.activo": True},
    "rocas_20ha": {"campo.hectareas": 20, "eventos.rocas.activo": True},
    "todo_20ha": {"campo.hectareas": 20, "eventos.incendio.activo": True, "eventos.rocas.activo": True,
                  "eventos.obstaculo_nuevo.activo": True, "falla.activa": True,
                  "comunicacion.perdida_mensajes": 0.1},
    # Prueba de estrés: eventos al azar seguidos y muchas explosiones (tractores perdidos)
    "azar_40ha": {"campo.hectareas": 40, "eventos.azar.activo": True, "eventos.azar.peso_explosion": 0.2},
    # Una partida como las del juego
    "juego_80ha": dict(JUEGO),
}


def _ruta_tabla(ruta):
    """Ruta absoluta de una tabla para evaluar: relativa a la carpeta actual o, si ahí no está, a la del proyecto (como
    la lee el modelo). Si no existe es un error: el modelo jugaría con una tabla vacía —es decir, con las reglas— sin
    avisar, y la comparación saldría "igual a las reglas" sin haber probado la tabla (pasó el 30/11)."""
    ruta = Path(ruta)
    if not ruta.is_absolute():
        ruta = ruta.resolve() if ruta.exists() else RAIZ / ruta
    if not ruta.exists():
        raise FileNotFoundError(f"no existe la tabla {ruta}: sin ella M3 jugaría con las reglas")
    return ruta


def evaluar(semillas=10, nucleos=None, ruta=TABLA_DEFECTO, flotas=(2, 3, 4), escenarios=None, salida=None,
            semilla0=9000, con_reglas=True, extra=None):
    """M3 con reglas contra M3 con Q-learning en los mismos escenarios y semillas (semillas nuevas: 9000+, que el
    entrenamiento no usó; para escoger entre tablas se usan otras, 8500+, y las 9000+ quedan para la prueba final).
    `extra` se aplica solo a las corridas con Q (por ejemplo, otras `aprendizaje.decisiones`)."""
    from concurrent.futures import ProcessPoolExecutor
    import os
    import pandas as pd
    nucleos = nucleos or max(1, (os.cpu_count() or 2) - 1)
    ruta = _ruta_tabla(ruta)
    tareas, nombres = [], []
    for nombre, cambios in (escenarios or ESCENARIOS_EVAL).items():
        for n in flotas:
            for s in range(semillas):
                c = {**cambios, "flota.n_tractores": n, "mecanismo": "M3", "semilla": semilla0 + s}
                for usar_q in ((False, True) if con_reglas else (True,)):
                    tareas.append((c, usar_q, str(ruta), extra or {}))
                    nombres.append(nombre)
    with ProcessPoolExecutor(max_workers=nucleos) as ex:
        filas = list(ex.map(_evaluar_uno, tareas))
    for f, nombre in zip(filas, nombres):
        f["escenario"] = nombre
    df = pd.DataFrame(filas)
    if salida:
        Path(salida).parent.mkdir(parents=True, exist_ok=True)
        df.to_csv(salida, index=False)
    return df


# ============================================================================ gráficas y política
def politica(tabla):
    """Tabla de la política aprendida: por decisión y estado, la mejor acción, sus valores Q y cuántas veces se probó."""
    import pandas as pd
    filas = []
    for dec, estados in tabla.q.items():
        for s, q in estados.items():
            n = tabla.n[dec].get(s, [0] * len(q))
            probadas = [i for i in range(len(q)) if n[i] > 0]
            if not probadas:
                continue
            mejor = max(probadas, key=lambda i: q[i])
            filas.append({"decision": dec, "quien": QUIEN[dec], "estado": s, "mejor": ACCIONES[dec][mejor],
                          "visitas": sum(n), **{f"q_{a}": round(q[i], 3) for i, a in enumerate(ACCIONES[dec])},
                          **{f"n_{a}": n[i] for i, a in enumerate(ACCIONES[dec])}})
    return pd.DataFrame(filas).sort_values(["decision", "visitas"], ascending=[True, False])


def graficar(curva_csv, evaluacion_csv, carpeta):
    """Curva de aprendizaje (retorno y área quemada) y comparación M3 con reglas contra M3 con Q-learning."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import pandas as pd
    carpeta = Path(carpeta)
    carpeta.mkdir(parents=True, exist_ok=True)
    salidas = []
    tinta, gris, azul, naranja = "#1f2933", "#7b8794", "#2f6fb0", "#d9822b"
    banco_csv = Path(curva_csv).with_name(Path(curva_csv).stem + "_banco.csv") if curva_csv else None
    if banco_csv is not None and banco_csv.exists():
        b = pd.read_csv(banco_csv)
        q = b[b.politica == "q"]
        r = b[b.politica == "reglas"].iloc[0]
        metricas = [("area_quemada_ha", "Área quemada (ha), menos es mejor"), ("cobertura", "Cobertura, más es mejor"),
                    ("estorbos_emergencia", "Pasos que se estorbó a la pipa/grúa")]
        fig, ejes = plt.subplots(1, 3, figsize=(13, 3.8))
        for ax, (m, titulo) in zip(ejes, metricas):
            ax.plot(q["episodio"], q[m], color=azul, lw=2, marker="o", ms=3, label="M3 + Q-learning (sin explorar)")
            ax.axhline(r[m], color=gris, lw=1.5, ls="--", label="M3 con reglas")
            ax.set_title(titulo, color=tinta, fontsize=10, loc="left")
            ax.set_xlabel("episodios de entrenamiento")
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(alpha=0.25)
        ejes[0].legend(frameon=False, fontsize=8)
        fig.suptitle(f"Curva de aprendizaje en un banco fijo de {len(BANCO)} corridas", x=0.01, ha="left",
                     fontsize=11, color=tinta)
        fig.tight_layout()
        ruta = carpeta / "q_m3_curva.png"
        fig.savefig(ruta, dpi=150)
        plt.close(fig)
        salidas.append(ruta)
    elif curva_csv and Path(curva_csv).exists():
        c = pd.read_csv(curva_csv)
        v = max(20, len(c) // 30)
        fig, ejes = plt.subplots(1, 2, figsize=(11, 3.8))
        ejes[0].plot(c["episodio"], c["retorno"], color=gris, alpha=0.25, lw=0.7)
        ejes[0].plot(c["episodio"], c["retorno"].rolling(v, min_periods=1).mean(), color=azul, lw=2)
        ejes[0].set_title("Retorno por episodio (media móvil)", color=tinta, fontsize=11, loc="left")
        ejes[0].set_xlabel("episodio")
        inc = c[c["incendio"]]
        ejes[1].plot(inc["episodio"], inc["area_quemada_ha"].rolling(max(10, v // 2), min_periods=1).mean(),
                     color=naranja, lw=2)
        ejes[1].set_title("Área quemada en episodios con incendio (ha)", color=tinta, fontsize=11, loc="left")
        ejes[1].set_xlabel("episodio")
        for ax in ejes:
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(alpha=0.25)
        fig.tight_layout()
        ruta = carpeta / "q_m3_curva.png"
        fig.savefig(ruta, dpi=150)
        plt.close(fig)
        salidas.append(ruta)
    if evaluacion_csv and Path(evaluacion_csv).exists():
        e = pd.read_csv(evaluacion_csv)
        metricas = [("area_quemada_ha", "Área quemada (ha)"), ("cobertura", "Cobertura"),
                    ("estorbos_emergencia", "Pasos que se estorbó a la pipa/grúa"), ("T_h", "Tiempo total (h)")]
        g = e.groupby(["escenario", "q"])[[m for m, _ in metricas]].mean().reset_index()
        esc = list(dict.fromkeys(g["escenario"]))
        fig, ejes = plt.subplots(1, len(metricas), figsize=(4 * len(metricas), 3.8))
        for ax, (m, titulo) in zip(ejes, metricas):
            x = range(len(esc))
            reglas = [g[(g.escenario == s_) & (~g.q)][m].mean() for s_ in esc]
            conq = [g[(g.escenario == s_) & (g.q)][m].mean() for s_ in esc]
            ax.bar([i - 0.2 for i in x], reglas, 0.4, color=gris, label="M3 reglas")
            ax.bar([i + 0.2 for i in x], conq, 0.4, color=azul, label="M3 + Q-learning")
            ax.set_xticks(list(x))
            ax.set_xticklabels([s_.replace("_", chr(10)) for s_ in esc], fontsize=8)
            ax.set_title(titulo, color=tinta, fontsize=10, loc="left")
            ax.spines[["top", "right"]].set_visible(False)
            ax.grid(axis="y", alpha=0.25)
        ejes[0].legend(frameon=False, fontsize=8)
        fig.tight_layout()
        ruta = carpeta / "q_m3_comparacion.png"
        fig.savefig(ruta, dpi=150)
        plt.close(fig)
        salidas.append(ruta)
    return salidas


# ============================================================================ línea de comandos
def main(argv=None):
    p = argparse.ArgumentParser(prog="python -m siembra.aprendizaje", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("entrenar", help="entrena la tabla Q con episodios al azar")
    e.add_argument("--episodios", type=int, default=3000)
    e.add_argument("--nucleos", type=int, default=None)
    e.add_argument("--semilla", type=int, default=0)
    e.add_argument("--salida", default=str(TABLA_DEFECTO))
    e.add_argument("--continuar", action="store_true", help="parte de la tabla que ya está en --salida")
    e.add_argument("--curva", default=str(RAIZ / "resultados" / "q_m3_aprendizaje.csv"))
    e.add_argument("--evaluar-cada", type=int, default=250, help="episodios entre evaluaciones en el banco fijo (0 = no)")
    e.add_argument("--guardar-cada", type=int, default=0,
                   help="guarda una copia cada tantos episodios (<salida>_ep<n>.json) para escoger la mejor (0 = no)")
    v = sub.add_parser("evaluar", help="M3 con reglas contra M3 con Q-learning")
    v.add_argument("--semillas", type=int, default=10)
    v.add_argument("--semilla0", type=int, default=9000,
                   help="primera semilla (9000 = prueba final; 8500 = validación para escoger entre tablas)")
    v.add_argument("--nucleos", type=int, default=None)
    v.add_argument("--tabla", default=str(TABLA_DEFECTO))
    v.add_argument("--salida", default=str(RAIZ / "resultados" / "q_m3_evaluacion.csv"))
    args = p.parse_args(argv)
    if args.cmd == "entrenar":
        base = TablaQ.cargar(args.salida) if args.continuar else None
        entrenar(args.episodios, args.nucleos, args.semilla, args.salida, tabla=base, curva=args.curva,
                 evaluar_cada=args.evaluar_cada, guardar_cada=args.guardar_cada)
        print(f"tabla en {args.salida}")
    else:
        df = evaluar(args.semillas, args.nucleos, args.tabla, salida=args.salida, semilla0=args.semilla0)
        cols = ["area_quemada_ha", "cobertura", "T_h", "W_espera_h", "estorbos_emergencia", "colisiones",
                "entradas_prohibidas", "entradas_fuego", "estancado"]
        print(df.groupby(["escenario", "flota.n_tractores", "q"])[cols].mean().round(3).to_string())
        print(f"detalle en {args.salida}")
        carpeta = Path(args.salida).parent
        politica(TablaQ.cargar(args.tabla)).to_csv(carpeta / "q_m3_politica.csv", index=False)
        for ruta in graficar(carpeta / "q_m3_aprendizaje.csv", args.salida, carpeta):
            print(f"figura {ruta}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
