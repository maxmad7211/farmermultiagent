"""Simulación en vivo: corre `ModeloSiembra` paso a paso y publica cada paso como un frame JSON.

La lógica del modelo no cambia: `ModeloEnVivo` solo agrega la publicación al final de `setup()` y
de `step()`. Cada frame se serializa a texto una sola vez, al publicarse, y las respuestas de
`/frames` se arman concatenando esos textos.
"""

import hashlib
import json
import math
import sys
import threading
import time
import traceback

import numpy as np

from siembra import VERSION_ESQUEMA, telemetria
from siembra.config import validar
from siembra.modelo import COLUMNAS_SERIE, ModeloSiembra
from . import remoto

CALCULANDO, TERMINADA, ERROR = "calculando", "terminada", "error"
VENTANA_EN_VIVO = 12   # en vivo (M3): pasos que el modelo puede ir adelante del último frame que pidió Unity
TIPOS_EVENTO = ("incendio", "roca", "avioneta", "falla", "explosion")


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------

def a_texto(obj):
    """Texto JSON de una respuesta: UTF-8 sin escapar, sin espacios y sin NaN."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def sin_nulos(obj):
    """Copia sin `None`: los números faltantes pasan a -1 (después de `telemetria.a_json`)."""
    if isinstance(obj, dict):
        return {k: sin_nulos(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [sin_nulos(v) for v in obj]
    return -1 if obj is None else obj


def ordenar(obj):
    """Copia con las llaves de cada objeto en orden alfabético (el orden del JSON canónico)."""
    if isinstance(obj, dict):
        return {k: ordenar(obj[k]) for k in sorted(obj)}
    if isinstance(obj, list):
        return [ordenar(v) for v in obj]
    return obj


def ordenar_mensaje(m):
    """`ordenar` especializado para el mensaje Unity (se llama una vez por tractor por paso)."""
    d = {k: m[k] for k in sorted(m)}
    d["pose"] = {k: d["pose"][k] for k in sorted(d["pose"])}
    d["objetivo"] = {k: d["objetivo"][k] for k in sorted(d["objetivo"])}
    return d


def sha256_canonico(obj):
    return hashlib.sha256(telemetria.json_canonico(obj).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Frames
# ---------------------------------------------------------------------------

def fila_fipa(msg):
    """Un mensaje del bus con las columnas de `modelo._df_mensajes` (u NaN -> -1.0, x None -> -1)."""
    c = msg.contenido
    x, u = c.get("x", -1), float("nan")
    if msg.performativa == "accept-proposal":
        x = c["tarea"]["x"] if "tarea" in c else -1   # M3 — la adjudicación urgente no lleva hilera
    elif msg.performativa == "propose" and c.get("ofertas"):
        x, u = c["ofertas"][0]["x"], c["ofertas"][0]["u"]
    ronda = c.get("ronda", -1)
    u = float(u)
    return {
        "t_envio": int(msg.t_envio),
        "t_entrega": int(msg.t_entrega),
        "performativa": str(msg.performativa),
        "emisor": str(msg.emisor),
        "receptor": str(msg.receptor),
        "evento": str(c.get("evento", "") or "") if msg.performativa == "inform" else "",
        "tipo_tarea": str(c.get("tipo") or ""),
        "x": -1 if x is None else int(x),
        "ronda": -1 if ronda is None else int(ronda),
        "u": u if math.isfinite(u) else -1.0,
        "perdido": bool(msg.perdido),
    }


def _numero(v):
    f = float(v)
    return f if math.isfinite(f) else -1.0


class ConstructorFrames:
    """Arma el frame de cada paso a partir del estado del modelo (lleva la cuenta de lo ya publicado)."""

    def __init__(self, roles):
        self.roles = dict(roles)   # agente -> implemento inicial
        self.i_pasos = 0           # filas de modelo.filas_pasos ya publicadas
        self.i_log = 0             # mensajes de modelo.bus.log ya publicados
        self.n_surcadas = 0
        self.n_sembradas = 0
        # M3 — lo ya publicado
        self.zona_v = 0
        self.i_iny = 0
        self.i_mundo = 0
        self.i_coord = 0
        self.i_q = 0
        self.ultima_q = {}
        self.i_ped = 0

    def frame(self, modelo, t):
        filas = modelo.filas_pasos[self.i_pasos:]
        self.i_pasos += len(filas)
        # Mismo orden que telemetria.exportar_unity: por t y después por nombre del agente (estable).
        filas = sorted((f for f in filas if f[0] == t), key=lambda f: str(f[1]))

        mensajes, extra, theta_en = [], [], {}
        for (tf, agente, x, y, theta, estado, implemento, intencion,
             ox, oy, tarea_x, carga, diesel) in filas:
            mensaje = telemetria._mensaje_unity(tf, agente, x, y, theta, estado, intencion,
                                                ox, oy, carga, implemento)
            mensajes.append(ordenar_mensaje(mensaje))
            extra.append({"agent_id": str(agente), "rol": self.roles.get(agente, ""),
                          "diesel": round(_numero(diesel), 4), "tarea_x": int(tarea_x)})
            theta_en[(int(x), int(y))] = mensaje["pose"]["theta"]

        campo = modelo.campo
        celdas = []
        for tipo, arreglo, contador, previo in ((0, campo.t_surcado, campo.n_surcadas, self.n_surcadas),
                                                (1, campo.t_sembrado, campo.n_sembradas, self.n_sembradas)):
            if contador == previo:
                continue  # en este paso no cambió ninguna celda de este tipo
            for x, y in zip(*np.nonzero(arreglo == t)):
                x, y = int(x), int(y)
                celdas.append({"x": x, "y": y, "tipo": tipo, "theta": theta_en.get((x, y), -1)})
        self.n_surcadas, self.n_sembradas = campo.n_surcadas, campo.n_sembradas

        log = modelo.bus.log
        nuevos = log[self.i_log:]
        self.i_log += len(nuevos)
        fipa = [fila_fipa(m) for m in nuevos]

        ultima = modelo.filas_serie[-1]
        serie = {}
        for nombre, v in zip(COLUMNAS_SERIE[1:], ultima[1:]):
            serie[nombre] = _numero(v) if nombre.endswith("_frac") else int(v)

        frame = {"t": int(t), "mensajes": mensajes, "extra": extra, "celdas": celdas,
                 "fipa": fipa, "serie": serie}
        if getattr(modelo, "coordinador", None) is not None:
            frame["m3"] = self._m3(modelo, t)   # solo M3: M0–M2 mandan exactamente lo mismo que antes
        return frame

    # ------------------------------------------------------------------ M3
    @staticmethod
    def _plano(celdas):
        out = []
        for c in celdas:
            out += [int(c[0]), int(c[1])]
        return out

    def _m3(self, modelo, t):
        """Lo que Unity necesita de M3 en este paso: cambios del fuego y de las rocas, la zona prohibida (solo
        cuando cambia), remolques, tractores destruidos y lo nuevo del registro (avisos, decisiones del
        coordinador y del Q-learning). Las celdas van como arreglos planos [x0, y0, x1, y1, ...] porque
        JsonUtility de Unity no lee arreglos anidados."""
        ev, co = modelo.eventos, modelo.coordinador
        cambios = getattr(ev, "cambios", {}) if ev.activo else {}
        out = {
            "fuego_on": self._plano(cambios.get("fuego_on", [])),
            "fuego_off": self._plano(cambios.get("fuego_off", [])),
            "rocas_on": [{"id": int(r["id"]), "tipo": str(r["tipo"]), "celdas": self._plano(r["celdas"])}
                         for r in cambios.get("rocas_on", [])],
            "rocas_off": self._plano([c for r in cambios.get("rocas_off", []) for c in r["celdas"]]),
            "fuego_n": len(ev.fuego),
            "quemadas_n": len(ev.quemadas),
            "zona_v": int(co.version_zona),
            "zona": [],
            "zona_cambio": False,
            "remolques": [{"grua": g, "remolcado": r} for g, r in sorted(modelo.remolques.items())],
            "destruidos": sorted(tr.nombre for tr in modelo.orden if getattr(tr, "destruido", False)),
            "inyectados": [],
            "registro": [],
            "pedidos": [],
            "remoto": int(bool(getattr(modelo, "remoto_activo", False))),
            "azar": int(bool(ev.azar.get("activo")) and not ev.azar_pausado) if ev.activo else 0,
        }
        nuevos_ped = ev.pedidos[self.i_ped:]
        self.i_ped += len(nuevos_ped)
        out["pedidos"] = [{"id": int(e["id"]), "tipo": str(e["tipo"]), "x": int(e["x"]), "y": int(e["y"]),
                           "origen": str(e["origen"])} for e in nuevos_ped]
        if co.version_zona != self.zona_v:
            self.zona_v = co.version_zona
            out["zona"] = self._plano(sorted(co.zona))
            out["zona_cambio"] = True
        nuevos = ev.inyectados[self.i_iny:]
        self.i_iny += len(nuevos)
        out["inyectados"] = [{"tipo": str(e.get("tipo", "")), "x": int(e.get("x", -1) or -1),
                              "y": int(e.get("y", -1) or -1), "tractor": str(e.get("tractor") or ""),
                              "id": int(e.get("id") or -1), "aplicado": bool(e.get("aplicado")),
                              "motivo": str(e.get("motivo") or ""),
                              "origen": str(e.get("origen") or e.get("por") or "")} for e in nuevos]
        filas = []
        for lista, attr in ((modelo.registro_mundo, "i_mundo"), (co.registro, "i_coord")):
            i = getattr(self, attr)
            filas += lista[i:]
            setattr(self, attr, len(lista))
        ap = getattr(modelo, "aprendiz", None)
        if ap is not None:
            from siembra.modelo import texto_motivo_q
            for d in ap.decisiones[self.i_q:]:
                clave = (d["agente"], d["decision"])
                previa = self.ultima_q.get(clave)
                self.ultima_q[clave] = (d["accion"], d["t"])
                if previa is not None and previa[0] == d["accion"] and d["t"] - previa[1] <= 1:
                    continue
                filas.append({"t": d["t"], "fuente": "aprendizaje", "tipo": d["decision"], "evento": d["accion"],
                              "tractor": "" if d["agente"] == "coord" else d["agente"],
                              "texto": d.get("texto") or "", "motivo": texto_motivo_q(d)})
            self.i_q = len(ap.decisiones)
        out["registro"] = [{"t": int(f["t"]), "fuente": str(f["fuente"]), "tipo": str(f["tipo"]),
                            "evento": str(f.get("evento") or ""), "tractor": str(f.get("tractor") or ""),
                            "texto": str(f.get("texto") or ""), "motivo": str(f.get("motivo") or "")}
                           for f in filas]
        return out


# ---------------------------------------------------------------------------
# Modelo y simulación
# ---------------------------------------------------------------------------

class ModeloEnVivo(ModeloSiembra):
    """`ModeloSiembra` que publica cada paso en su `Simulacion` (`self._simulacion`)."""

    def setup(self):
        super().setup()
        self.remoto_activo = False
        if self._simulacion.en_vivo:
            # La avioneta que sale al azar o que manda la otra persona la anima Unity (al chocar la manda de vuelta)
            self.eventos.delegar_avioneta = True
            self._simulacion.vista = remoto.armar_vista(self, 0)
        self._simulacion.publicar(self, 0)

    def step(self):
        sim = self._simulacion
        if sim.cancelada:
            self.stop()
            return
        if sim.en_vivo:
            # En vivo (M3): no se adelanta más de VENTANA_EN_VIVO pasos a lo que Unity ya pidió, para que un
            # evento que manda el usuario se vea casi en el momento; los eventos se aplican en este paso
            sim.esperar_turno(self.t)
            if sim.cancelada:
                self.stop()
                return
            for ev in sim.tomar_eventos():
                self.eventos.inyectar(ev)
            # Con alguien conectado desde su navegador, los eventos los manda esa persona (no salen al azar)
            self.remoto_activo = remoto.SALA.conectado()
            self.eventos.azar_pausado = self.remoto_activo
        super().step()
        if sim.en_vivo and self.t % (2 if self.remoto_activo else 10) == 0:
            sim.vista = remoto.armar_vista(self, self.t)
        sim.publicar(self, self.t)


class Simulacion:
    """Una corrida en vivo: sus frames publicados (texto JSON por paso), la escena y el resumen."""

    def __init__(self, id_sim, agente, cfg):
        self.id = id_sim
        self.agente = agente.nombre
        self.cfg = cfg
        self.mecanismo = cfg["mecanismo"]
        self.n_tractores = int(cfg["flota"]["n_tractores"])
        self.semilla = int(cfg["semilla"])
        self.frames = []            # frames[t] = texto JSON del paso t
        self.estado = CALCULANDO
        self.error = ""
        self.resumen = {}
        self.resumen_texto = "{}"
        self.escena_texto = ""
        self.sembrado_frac = 0.0
        self.pasos_totales = -1
        self.tiempo_computo_s = -1.0
        self.bytes_frames = 0
        self._constructor = None
        self._cancelar = threading.Event()
        self._lista = threading.Event()   # el setup terminó (o falló)
        self.hilo = None
        # En vivo (M3)
        self.en_vivo = bool(getattr(agente, "en_vivo", False))
        self._turno = threading.Condition()
        self._cursor = 0            # siguiente frame que Unity va a pedir
        self._eventos = []          # eventos de Unity que esperan al siguiente paso
        self.eventos_recibidos = 0
        self.vista = None           # lo que ve la otra persona conectada (servidor/remoto.py)
        self.visto_unity = 0.0      # última vez que Unity pidió frames (time.monotonic)

    # ------------------------------------------------------------------ control
    @property
    def cancelada(self):
        return self._cancelar.is_set()

    @property
    def lista(self):
        return self._lista.is_set()

    def cancelar(self):
        """Pide detener el cálculo; el modelo hace `stop()` al inicio de su siguiente paso."""
        self._cancelar.set()
        with self._turno:
            self._turno.notify_all()

    # ------------------------------------------------------------------ en vivo (M3)
    def marcar_cursor(self, desde):
        """Unity pidió frames desde `desde`: el modelo puede seguir hasta `desde + VENTANA_EN_VIVO`."""
        if not self.en_vivo:
            return
        self.visto_unity = time.monotonic()   # el control remoto sigue la partida que Unity tiene en pantalla
        with self._turno:
            if desde > self._cursor:
                self._cursor = desde
                self._turno.notify_all()

    def esperar_turno(self, t):
        with self._turno:
            while not self._cancelar.is_set() and t > self._cursor + VENTANA_EN_VIVO and not self._eventos:
                self._turno.wait(0.25)

    def inyectar(self, evento):
        """Encola un evento de Unity; se aplica al calcular el siguiente paso. Devuelve en qué paso."""
        with self._turno:
            self._eventos.append(dict(evento))
            self.eventos_recibidos += 1
            t_aplica = len(self.frames)
            self._turno.notify_all()
        return {"ok": True, "id": self.id, "evento": evento, "t_aplica": t_aplica}

    def tomar_eventos(self):
        with self._turno:
            eventos, self._eventos = self._eventos, []
        return eventos

    def esperar_lista(self, timeout=None):
        return self._lista.wait(timeout)

    def correr(self):
        """Repite `siembra.modelo.simular` con el modelo en vivo. Corre en el hilo de la simulación."""
        try:
            cfg = self.cfg
            validar(cfg)
            inicio = time.perf_counter()
            lado = cfg["campo"]["hectareas"] * 10000 / cfg["campo"]["celda_m"] ** 2
            max_pasos = int(cfg["simulacion"]["max_pasos_factor"] * lado) + 5000
            modelo = ModeloEnVivo({"cfg": cfg, "detalle": True, "seed": cfg["semilla"]})
            modelo._simulacion = self
            modelo.en_vivo = self.en_vivo
            self.modelo = modelo
            modelo.run(steps=max_pasos, display=False)
            if self.cancelada:
                self.error, self.estado = "cancelada", ERROR
                return
            if modelo.t >= max_pasos and not modelo.resumen["estancado"]:
                modelo.resumen["estancado"] = True
            resumen = modelo.resumen
            resumen["tiempo_computo_s"] = time.perf_counter() - inicio
            self.resumen = sin_nulos(telemetria.a_json(resumen))
            self.resumen_texto = a_texto(self.resumen)
            self.pasos_totales = len(self.frames)
            self.tiempo_computo_s = resumen["tiempo_computo_s"]
            self.estado = TERMINADA   # al final: quien ve "terminada" ya ve el resumen
        except Exception as e:  # noqa: BLE001 - el error se reporta por la API
            self.error = f"{type(e).__name__}: {e}"
            self.estado = ERROR
            print(f"[{self.id}] error en la simulación:", file=sys.stderr)
            traceback.print_exc()
        finally:
            self._lista.set()

    # ------------------------------------------------------------------ publicación
    def publicar(self, modelo, t):
        """Publica el paso t (lo llama el modelo en su hilo)."""
        if t == 0:
            self._constructor = ConstructorFrames((tr.nombre, tr.implemento) for tr in modelo.orden)
            self.escena_texto = a_texto(self._escena(modelo))
        if t != len(self.frames):
            raise RuntimeError(f"paso {t} fuera de orden: hay {len(self.frames)} frames publicados")
        frame = self._constructor.frame(modelo, t)
        texto = a_texto(frame)
        self.sembrado_frac = frame["serie"]["sembrado_frac"]
        self.bytes_frames += len(texto.encode("utf-8"))
        self.frames.append(texto)
        if t == 0:
            self._lista.set()

    def _escena(self, modelo):
        campo, cfg, d = modelo.campo, self.cfg, modelo.d
        escena = ordenar(telemetria._escena({"campo": campo.descripcion(),
                                             "celdas": {"tipo_base": campo.tipo_base()}}))
        return {
            "version_esquema": VERSION_ESQUEMA,
            "id": self.id,
            "mecanismo": self.mecanismo,
            "agente": self.agente,
            "semilla": self.semilla,
            "version_parametros": str(cfg.get("version_parametros", "")),
            "n_tractores": self.n_tractores,
            "agentes": [{"agent_id": tr.nombre, "rol": tr.implemento} for tr in modelo.orden],
            "derivados": {"paso_s": float(d["paso_s"]), "pasos_dia": float(d["pasos_dia"]),
                          "tolva_celdas": int(d["tolva_celdas"]),
                          "jornada_h": float(cfg["escala_tiempo"]["jornada_h"])},
            "escena": escena,
            "checksum_escena": sha256_canonico(escena),
            # solo M3 lleva las llaves (M0–M2 quedan byte por byte como antes)
            **({"en_vivo": True} if self.en_vivo else {}),
            **({"remoto": {"url": remoto.SALA.url, "codigo": remoto.SALA.codigo}}
               if self.en_vivo and remoto.SALA.url else {}),
        }

    # ------------------------------------------------------------------ respuestas
    @property
    def terminada(self):
        """True cuando ya no se van a publicar más frames (terminó bien o con error)."""
        return self.estado != CALCULANDO

    def estado_dict(self):
        estado = self.estado        # se lee primero: si dice "terminada", el resumen ya está
        n = len(self.frames)
        return {
            "id": self.id,
            "mecanismo": self.mecanismo,
            "agente": self.agente,
            "n_tractores": self.n_tractores,
            "semilla": self.semilla,
            "estado": estado,
            "error": self.error,
            "t_calculado": n - 1,
            "terminada": estado != CALCULANDO,
            "sembrado_frac": self.sembrado_frac,
            "resumen": self.resumen if estado == TERMINADA else {},
        }

    def frames_texto(self, desde, maximo):
        """Respuesta de /frames: O(frames pedidos), concatenando los textos ya serializados."""
        terminada = self.terminada  # antes de contar: si ya terminó, n es el total
        n = len(self.frames)
        partes = self.frames[desde:min(n, desde + maximo)] if desde < n else []
        hasta = desde + len(partes) - 1 if partes else -1
        cabeza = a_texto({"id": self.id, "desde": desde, "hasta": hasta, "t_calculado": n - 1,
                          "terminada": terminada})
        return cabeza[:-1] + ',"frames":[' + ",".join(partes) + "]}"
