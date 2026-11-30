"""M3 — despliegues pareados: aprender cuándo apartarse de la regla jugando la misma partida con cada acción.

En una decisión (un tractor al que el fuego le tapa la hilera, uno que estorba a la pipa, cuántas pipas mandar), se
copia la partida completa tal como está —posiciones, fuego, mensajes en camino y el estado de los generadores
aleatorios— y se juega cada acción permitida hasta el final, con las reglas en todo lo demás. Como las copias arrancan
idénticas, la diferencia de puntaje (celdas sembradas − 0.1 × tractores × pasos: cobertura y tiempo) es casi solo el
efecto de esa acción. No la tapa la suerte del resto de la partida, que es lo que hacía tan ruidoso aprender del
resultado de partidas enteras (docs/m3_qlearning.md, "Aprendizaje v2" y "Rocas fijas y recompensas nuevas").

Es mejora de política sobre las reglas por Monte Carlo con números aleatorios comunes: mide la ventaja de apartarse una
vez de la regla en ese estado, que es justo lo que hace falta para mejorarla.

La tabla que sale es una `TablaQ` normal (`meta.metodo = "despliegues"`, que decide igual que "v2", con promedio exacto):
en cada estado guarda, por acción, el promedio y la varianza de su diferencia de puntaje contra la acción de la regla
(que vale 0). Al jugar usa la regla salvo que otra acción sea mejor con confianza (`z` errores estándar y `n_min`
comparaciones). En el juego no sigue aprendiendo: lo que se aprende jugando (recompensas por paso) es otra cosa y
mezclarlo le movería los promedios.

Uso::

    python -m siembra.despliegues recolectar --episodios 2000 --nucleos 12 --datos resultados/despliegues/datos.jsonl
    python -m siembra.despliegues tabla --datos resultados/despliegues/datos.jsonl --z 1 --n-min 20 --salida q.json
"""

import argparse
import copy
import json
import random
import time
from pathlib import Path

from .aprendizaje import ACCIONES, R_PASO, TablaQ, _episodio_aleatorio

METODO = "despliegues"
DECISIONES = ("hilera", "paso", "pipas")   # las que el juego decide con la tabla (aprendizaje.decisiones)
POR_EPISODIO = 4                         # decisiones que se comparan en cada partida


def _copiable():
    """agentpy contesta a un atributo que falta con un mensaje que vuelve a pedir atributos; en un objeto a medio
    copiar (copy.deepcopy) eso se cicla. Esta versión contesta lo mismo sin el ciclo: solo cambia el texto del error."""
    import agentpy.objects as obj
    if getattr(obj.Object.__getattr__, "_copiable", False):
        return

    def __getattr__(self, key):
        raise AttributeError(key)

    __getattr__._copiable = True
    obj.Object.__getattr__ = __getattr__


def puntaje(resumen, n_tractores):
    """Cobertura y tiempo en celdas: celdas sembradas − 0.1 por tractor por paso (como el premio final)."""
    return resumen["n_sembradas"] + R_PASO * n_tractores * resumen["T_pasos"]


def _modelo(cfg, tabla):
    """Un modelo listo para avanzar paso a paso (lo mismo que hace `simular` antes de correr)."""
    from .config import validar
    from .modelo import ModeloSiembra
    validar(cfg)
    lado = cfg["campo"]["hectareas"] * 10000 / cfg["campo"]["celda_m"] ** 2
    max_pasos = int(cfg["simulacion"]["max_pasos_factor"] * lado) + 5000
    m = ModeloSiembra({"cfg": cfg, "detalle": False, "seed": cfg["semilla"]})
    m._tabla_q = tabla
    m.sim_setup(steps=max_pasos)
    return m


def _hasta_el_final(m):
    while m.running:
        m.sim_step()
    m.end()
    return m.resumen


class _Forzada:
    """Tabla de una copia: en la decisión número `indice` del aprendiz toma `accion` (si es la decisión y el estado
    esperados y la acción se permite); en todas las demás decide como la tabla de siempre."""

    def __init__(self, base, aprendiz, indice, accion, esperado):
        self.base, self.aprendiz, self.indice, self.accion, self.esperado = base, aprendiz, indice, accion, esperado
        self.forzo = False

    def elegir(self, decision, estado, permitidas, regla):
        if (len(self.aprendiz.decisiones) == self.indice and (decision, estado) == self.esperado
                and self.accion in permitidas):
            self.forzo = True
            return self.accion, True
        return self.base.elegir(decision, estado, permitidas, regla)

    def __getattr__(self, k):
        if k.startswith("__") or k == "base":
            raise AttributeError(k)
        return getattr(self.base, k)


def _escoger(decisiones, k, rng):
    """Hasta k decisiones de la partida con más de una acción permitida, cada una de un estado distinto (si no, las
    que se repiten mil veces —un tractor esperando paso a paso— se llevarían todas las comparaciones)."""
    grupos = {}
    for i, d in enumerate(decisiones):
        if d["decision"] in DECISIONES and len(d["permitidas"]) > 1:
            grupos.setdefault((d["decision"], d["estado"]), []).append(i)
    llaves = sorted(grupos)
    rng.shuffle(llaves)
    return sorted(rng.choice(grupos[g]) for g in llaves[:k])


def _episodio(args):
    """Juega una partida con la política base y luego, en `por_episodio` de sus decisiones, la copia y juega cada
    acción alternativa hasta el final. Devuelve una muestra por decisión comparada."""
    cambios, base_dict, por_episodio, semilla, verificar = args
    _copiable()
    from .config import aplicar, cargar_config
    rng = random.Random(semilla)
    cfg = aplicar(cargar_config(), {**cambios, "mecanismo": "M3", "aprendizaje.activo": True,
                                    "aprendizaje.modo": "usar", "aprendizaje.decisiones": list(DECISIONES)})
    n = cfg["flota"]["n_tractores"]
    inicio = time.perf_counter()
    m = _modelo(cfg, TablaQ.desde_dict(base_dict))
    r0 = _hasta_el_final(m)
    p0 = puntaje(r0, n)
    decisiones = m.aprendiz.decisiones
    escogidas = _escoger(decisiones, por_episodio, rng)
    muestras, revisadas = [], 0
    if escogidas:
        m = _modelo(cfg, TablaQ.desde_dict(base_dict))
        for i in escogidas:
            d = decisiones[i]
            while m.running and m.t < d["t"] - 1:
                m.sim_step()
            if not m.running or len(m.aprendiz.decisiones) > i:
                continue
            acciones = ACCIONES[d["decision"]]
            hecha = acciones.index(d["accion"])
            esperado = (d["decision"], d["estado"])
            otras = [acciones.index(a) for a in d["permitidas"] if acciones.index(a) != hecha]
            if verificar:
                otras.append(hecha)   # la misma acción tiene que dar exactamente la partida original
            difs, quemado = {}, {}
            for a in otras:
                c = copy.deepcopy(m)
                f = _Forzada(c.aprendiz.tabla, c.aprendiz, i, a, esperado)
                c.aprendiz.tabla = f
                r = _hasta_el_final(c)
                if not f.forzo:
                    continue
                if a == hecha:
                    revisadas += 1
                    if puntaje(r, n) != p0:
                        raise RuntimeError(f"la copia no repite la partida ({cambios}, decisión {i})")
                    continue
                difs[a] = round(puntaje(r, n) - p0, 3)
                quemado[a] = round(r.get("area_quemada_ha", 0.0) - r0.get("area_quemada_ha", 0.0), 3)
            if difs:
                muestras.append({"decision": d["decision"], "estado": d["estado"], "hecha": hecha,
                                 "regla": acciones.index(d["regla"]), "t": d["t"], "agente": d["agente"],
                                 "difs": {str(a): v for a, v in difs.items()},
                                 "quemado": {str(a): v for a, v in quemado.items()}})
    return {"muestras": muestras, "revisadas": revisadas, "seg": time.perf_counter() - inicio,
            "hectareas": cambios.get("campo.hectareas"), "decisiones": len(decisiones), "puntaje": p0}


def tareas(episodios, semilla, base=None, por_episodio=POR_EPISODIO, verificar=False):
    """Las partidas de entrenamiento (las mismas de `aprendizaje.entrenar`: tamaños, flotas y eventos al azar)."""
    rng = random.Random(semilla)
    base_dict = (base or TablaQ()).estado_dict()
    return [(_episodio_aleatorio(rng), base_dict, por_episodio, rng.randrange(1 << 30), verificar)
            for _ in range(episodios)]


def recolectar(episodios, nucleos=None, semilla=77, datos=None, base=None, por_episodio=POR_EPISODIO, desde=0,
               verbose=True, verificar=False):
    """Corre las partidas en paralelo y va agregando sus muestras a `datos` (una por línea, JSON). Con `desde` se
    salta las primeras (para seguir una recolección que se cortó). Devuelve las muestras."""
    from concurrent.futures import ProcessPoolExecutor
    import os
    nucleos = nucleos or max(1, (os.cpu_count() or 2) - 1)
    lista = tareas(episodios, semilla, base, por_episodio, verificar)[desde:]
    todas = []
    f = None
    if datos:
        Path(datos).parent.mkdir(parents=True, exist_ok=True)
        f = open(datos, "a", encoding="utf-8")
    inicio = time.perf_counter()
    try:
        with ProcessPoolExecutor(max_workers=nucleos) as ex:
            for k, res in enumerate(ex.map(_episodio, lista), desde + 1):
                for mu in res["muestras"]:
                    mu["episodio"] = k
                    todas.append(mu)
                    if f:
                        f.write(json.dumps(mu, ensure_ascii=False) + "\n")
                if f:
                    f.flush()
                if verbose and (k % 50 == 0 or k == episodios):
                    print(f"[despliegues] {k}/{episodios} | muestras {len(todas)} | "
                          f"{time.perf_counter() - inicio:6.0f} s", flush=True)
    finally:
        if f:
            f.close()
    return todas


def leer(datos):
    with open(datos, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def tabla_de_muestras(muestras, z=1.0, n_min=20):
    """`TablaQ` con, por estado y acción, el promedio y la varianza de la diferencia de puntaje contra la acción que
    se tomó (la de la regla vale 0)."""
    t = TablaQ(meta={"metodo": METODO, "omega": 1.0, "z": float(z), "n_min": int(n_min),
                     "muestras": len(muestras), "entrenada": time.strftime("%Y-%m-%d %H:%M"),
                     "puntaje": "celdas sembradas - 0.1 x tractores x pasos"})
    for mu in muestras:
        t.actualizar(mu["decision"], mu["estado"], int(mu["hecha"]), 0.0)
        for a, v in mu["difs"].items():
            t.actualizar(mu["decision"], mu["estado"], int(a), float(v))
    return t


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("recolectar")
    r.add_argument("--episodios", type=int, default=2000)
    r.add_argument("--nucleos", type=int, default=None)
    r.add_argument("--semilla", type=int, default=77)
    r.add_argument("--por-episodio", type=int, default=POR_EPISODIO)
    r.add_argument("--desde", type=int, default=0)
    r.add_argument("--datos", required=True)
    t = sub.add_parser("tabla")
    t.add_argument("--datos", required=True)
    t.add_argument("--z", type=float, default=1.0)
    t.add_argument("--n-min", type=int, default=20)
    t.add_argument("--salida", required=True)
    a = p.parse_args(argv)
    if a.cmd == "recolectar":
        recolectar(a.episodios, a.nucleos, a.semilla, a.datos, por_episodio=a.por_episodio, desde=a.desde)
    else:
        tabla_de_muestras(leer(a.datos), a.z, a.n_min).guardar(a.salida)


if __name__ == "__main__":
    main()
