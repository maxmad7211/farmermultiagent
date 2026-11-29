"""API HTTP del backend (solo biblioteca estándar). Rutas en la sección 6 de CONTRATO.md de Unity."""

import json
import os
import random
import re
import sys
import threading
import time
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from siembra import VERSION_ESQUEMA, telemetria
from siembra.campo import Campo
from siembra.config import ErrorConfig, aplicar, cargar_config

from .agentes import AGENTES
from .simulacion import ERROR, TERMINADA, TIPOS_EVENTO, a_texto

VERSION_API = "1.0"
SERVICIO = "tractorgobrrr-backend"
N_TRACTORES_MIN, N_TRACTORES_MAX, N_TRACTORES_DEFECTO = 1, 4, 4
MAX_SIMULACIONES = 6          # simulaciones que se guardan en memoria (las más recientes)
MAX_FRAMES = 2000             # frames por respuesta de /frames
FRAMES_DEFECTO = 300
ESPERA_SETUP_S = 300          # máximo que POST espera a que el setup del modelo termine
DESCONEXIONES = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError)

_RUTA_SIM = re.compile(r"^/api/simulaciones/([^/]+)(?:/(escena|frames|resumen|eventos))?$")


class ErrorApi(Exception):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo = int(codigo)
        self.mensaje = mensaje


def _es_entero(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _rechazar_constante(nombre):
    raise ValueError(f"constante {nombre} no permitida")


class Backend:
    """Estado del servidor: los tres agentes de escenario y las últimas simulaciones."""

    def __init__(self, hectareas=80):
        cfg = aplicar(cargar_config(), {"campo.hectareas": hectareas})
        campo = Campo(cfg, random.Random(cfg["semilla"]))
        self.hectareas = hectareas
        self.agentes = OrderedDict((a.mecanismo, a(hectareas)) for a in AGENTES)
        self._sims = OrderedDict()
        self._lock = threading.Lock()
        self._contador = 0
        self.campo = {"ancho": campo.ancho, "alto": campo.alto, "y0": campo.y0, "y1": campo.y1,
                      "celda_m": telemetria._numero(campo.celda_m),
                      "deposito": {"x": int(campo.deposito[0]), "y": int(campo.deposito[1])}}
        self._salud = a_texto({"ok": True, "servicio": SERVICIO, "version_api": VERSION_API,
                               "version_esquema": VERSION_ESQUEMA, "hectareas": hectareas})
        self._escenarios = a_texto({
            "hectareas": hectareas,
            "n_tractores_defecto": N_TRACTORES_DEFECTO,
            "n_tractores_min": N_TRACTORES_MIN,
            "n_tractores_max": N_TRACTORES_MAX,
            "campo": self.campo,
            "escenarios": [a.escenario() for a in self.agentes.values()],
        })

    # ------------------------------------------------------------------ simulaciones
    def obtener(self, id_sim):
        with self._lock:
            return self._sims.get(id_sim)

    def simulaciones(self):
        with self._lock:
            return list(self._sims.values())

    def crear(self, datos):
        mecanismo, n, semilla = self._validar_peticion(datos)
        with self._lock:
            self._contador += 1
            id_sim = f"sim-{self._contador:04d}"
        try:
            sim = self.agentes[mecanismo].lanzar(id_sim, n, semilla)
        except ErrorConfig as e:
            raise ErrorApi(400, str(e)) from e
        if not sim.esperar_lista(ESPERA_SETUP_S):
            sim.cancelar()
            raise ErrorApi(500, "el setup de la simulación no terminó a tiempo")
        if sim.estado == ERROR and not sim.frames:
            raise ErrorApi(500, f"no se pudo iniciar la simulación: {sim.error}")
        expulsadas = []
        with self._lock:
            self._sims[id_sim] = sim
            while len(self._sims) > MAX_SIMULACIONES:
                expulsadas.append(self._sims.popitem(last=False)[1])
        for vieja in expulsadas:
            vieja.cancelar()
        return {"id": sim.id, "mecanismo": sim.mecanismo, "n_tractores": sim.n_tractores,
                "semilla": sim.semilla, "estado": sim.estado}

    def borrar(self, id_sim):
        with self._lock:
            sim = self._sims.pop(id_sim, None)
        if sim is None:
            return False
        sim.cancelar()
        return True

    def cerrar(self):
        """Detiene todas las simulaciones que sigan calculando."""
        for sim in self.simulaciones():
            sim.cancelar()

    def _validar_peticion(self, datos):
        if not isinstance(datos, dict):
            raise ErrorApi(400, "el cuerpo debe ser un objeto JSON")
        mecanismo = datos.get("mecanismo")
        if not isinstance(mecanismo, str) or mecanismo not in self.agentes:
            raise ErrorApi(400, f"mecanismo debe ser uno de {', '.join(self.agentes)}, no {mecanismo!r}")
        n = datos.get("n_tractores", N_TRACTORES_DEFECTO)
        if not (_es_entero(n) and N_TRACTORES_MIN <= n <= N_TRACTORES_MAX):
            raise ErrorApi(400, f"n_tractores debe ser un entero entre {N_TRACTORES_MIN} y "
                                f"{N_TRACTORES_MAX}, no {n!r}")
        semilla = datos.get("semilla", 0)
        if not (_es_entero(semilla) and semilla >= 0):
            raise ErrorApi(400, f"semilla debe ser un entero >= 0, no {semilla!r}")
        return mecanismo, n, semilla

    @staticmethod
    def _validar_evento(sim, datos):
        """Evento de Unity para una simulación en vivo (M3): {"tipo", "x", "y"} o {"tipo", "tractor"}."""
        if not sim.en_vivo:
            raise ErrorApi(409, f"la simulación {sim.id} ({sim.mecanismo}) no acepta eventos; solo M3 en vivo")
        if sim.terminada:
            raise ErrorApi(409, f"la simulación {sim.id} ya terminó")
        if not isinstance(datos, dict):
            raise ErrorApi(400, "el cuerpo debe ser un objeto JSON")
        tipo = datos.get("tipo")
        if tipo not in TIPOS_EVENTO:
            raise ErrorApi(400, f"tipo debe ser uno de {', '.join(TIPOS_EVENTO)}, no {tipo!r}")
        evento = {"tipo": tipo}
        if tipo in ("incendio", "roca", "avioneta"):
            for k in ("x", "y"):
                v = datos.get(k)
                if not (_es_entero(v) and 0 <= v < 10000):
                    raise ErrorApi(400, f"{k} debe ser un entero >= 0 (celda), no {v!r}")
                evento[k] = v
            for k in ("ancho", "alto"):
                if k in datos:
                    v = datos[k]
                    if not (_es_entero(v) and 1 <= v <= 3):
                        raise ErrorApi(400, f"{k} debe ser un entero entre 1 y 3, no {v!r}")
                    evento[k] = v
            if tipo == "avioneta" and datos.get("por") in ("azar", "remoto"):
                evento["por"] = datos["por"]   # Unity avisa que chocó la avioneta que pidió el azar o la otra persona
        else:
            tractor = datos.get("tractor", "")
            if tractor is not None and not isinstance(tractor, str):
                raise ErrorApi(400, f"tractor debe ser el nombre de un tractor (T1, T2...), no {tractor!r}")
            evento["tractor"] = tractor or ""   # "" = que escoja el backend (la API no manda null)
        return evento

    # ------------------------------------------------------------------ rutas
    def atender(self, metodo, ruta, consulta, cuerpo):
        """Devuelve (código, texto JSON). Lanza ErrorApi para respuestas de error."""
        if len(ruta) > 1:
            ruta = ruta.rstrip("/")
        if ruta == "/api/salud":
            self._metodos(metodo, "GET")
            return 200, self._salud
        if ruta == "/api/remoto":
            self._metodos(metodo, "GET")
            from . import remoto
            return 200, a_texto({"activo": bool(remoto.SALA.url), "url": remoto.SALA.url,
                                 "codigo": remoto.SALA.codigo if remoto.SALA.url else "",
                                 "conectados": len(remoto.SALA.conectados())})
        if ruta == "/api/escenarios":
            self._metodos(metodo, "GET")
            return 200, self._escenarios
        if ruta == "/api/agentes":
            self._metodos(metodo, "GET")
            return 200, a_texto({"agentes": [a.info() for a in self.agentes.values()]})
        if ruta == "/api/simulaciones":
            self._metodos(metodo, "POST")
            return 201, a_texto(self.crear(self._json(cuerpo)))

        m = _RUTA_SIM.match(ruta)
        if not m:
            raise ErrorApi(404, f"ruta inexistente: {ruta}")
        id_sim, sub = m.group(1), m.group(2)
        sim = self.obtener(id_sim)
        if sim is None:
            raise ErrorApi(404, f"no existe la simulación {id_sim!r}")
        if sub is None:
            self._metodos(metodo, "GET", "DELETE")
            if metodo == "DELETE":
                if not self.borrar(id_sim):
                    raise ErrorApi(404, f"no existe la simulación {id_sim!r}")
                return 200, a_texto({"ok": True})
            return 200, a_texto(sim.estado_dict())
        if sub == "eventos":
            self._metodos(metodo, "POST")
            evento = self._validar_evento(sim, self._json(cuerpo))
            return 202, a_texto(sim.inyectar(evento))
        self._metodos(metodo, "GET")
        if sub == "escena":
            return 200, sim.escena_texto
        if sub == "frames":
            desde = self._entero(consulta, "desde", 0)
            maximo = self._entero(consulta, "max", FRAMES_DEFECTO)
            sim.marcar_cursor(max(0, desde))
            return 200, sim.frames_texto(max(0, desde), min(max(0, maximo), MAX_FRAMES))
        # resumen
        estado = sim.estado
        if estado == TERMINADA:
            return 200, sim.resumen_texto
        if estado == ERROR:
            raise ErrorApi(409, f"la simulación terminó con error, no hay resumen: {sim.error}")
        raise ErrorApi(409, f"la simulación {id_sim} aún no termina (t_calculado={len(sim.frames) - 1})")

    @staticmethod
    def _metodos(metodo, *permitidos):
        if metodo not in permitidos:
            e = ErrorApi(405, f"método {metodo} no permitido aquí (usa {', '.join(permitidos)})")
            e.permitidos = permitidos
            raise e

    @staticmethod
    def _json(cuerpo):
        try:
            texto = cuerpo.decode("utf-8-sig")
            return json.loads(texto, parse_constant=_rechazar_constante) if texto.strip() else {}
        except (UnicodeDecodeError, ValueError) as e:
            raise ErrorApi(400, f"JSON malformado: {e}") from e

    @staticmethod
    def _entero(consulta, nombre, defecto):
        valores = consulta.get(nombre)
        if not valores:
            return defecto
        try:
            return int(valores[-1])
        except ValueError:
            raise ErrorApi(400, f"{nombre} debe ser un entero, no {valores[-1]!r}") from None


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class Manejador(BaseHTTPRequestHandler):
    server_version = "Tractorgobrrr/" + VERSION_API
    protocol_version = "HTTP/1.1"   # keep-alive: todas las respuestas llevan Content-Length
    timeout = 120                   # cierra conexiones inactivas

    def do_GET(self):
        self._atender("GET")

    def do_POST(self):
        self._atender("POST")

    def do_DELETE(self):
        self._atender("DELETE")

    def do_PUT(self):
        self._atender("PUT")

    def do_PATCH(self):
        self._atender("PATCH")

    def handle(self):
        try:
            super().handle()
        except DESCONEXIONES:
            self.close_connection = True

    def _leer_cuerpo(self):
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            partes = []
            while True:
                tam = int(self.rfile.readline().split(b";")[0].strip() or b"0", 16)
                if tam == 0:
                    while self.rfile.readline() not in (b"\r\n", b"\n", b""):
                        pass
                    return b"".join(partes)
                partes.append(self.rfile.read(tam))
                self.rfile.readline()
        largo = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(largo) if largo > 0 else b""

    def _atender(self, metodo):
        url = urlsplit(self.path)
        extra = {}
        try:
            cuerpo = self._leer_cuerpo()
        except ValueError as e:   # Content-Length o chunk inválido: la conexión ya no es confiable
            self.close_connection = True
            self._responder(400, a_texto({"error": f"petición inválida: {e}"}))
            return
        try:
            codigo, texto = self.server.backend.atender(metodo, url.path, parse_qs(url.query), cuerpo)
        except ErrorApi as e:
            codigo, texto = e.codigo, a_texto({"error": e.mensaje})
            if getattr(e, "permitidos", None):
                extra["Allow"] = ", ".join(e.permitidos)
        except DESCONEXIONES:
            raise
        except Exception as e:  # noqa: BLE001
            codigo, texto = 500, a_texto({"error": f"error interno: {type(e).__name__}: {e}"})
            self.log_error("error interno en %s %s: %r", metodo, self.path, e)
        self._responder(codigo, texto, extra)

    def _responder(self, codigo, texto, extra=None):
        datos = texto.encode("utf-8")
        self.send_response(codigo)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(datos)

    def send_error(self, code, message=None, explain=None):
        """Errores de la biblioteca estándar (petición malformada, método no soportado) también en JSON."""
        try:
            frase = HTTPStatus(code).phrase
        except ValueError:
            frase = ""
        datos = a_texto({"error": message or frase}).encode("utf-8")
        self.close_connection = True
        self.send_response(code, message)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Connection", "close")
        self.send_header("Content-Length", str(len(datos)))
        self.end_headers()
        if getattr(self, "command", None) != "HEAD" and code >= 200 and code not in (204, 304):
            self.wfile.write(datos)

    # Logs mínimos: no se registran los GET exitosos (el cliente los repite varias veces por segundo).
    def log_request(self, code="-", size="-"):
        codigo = code.value if isinstance(code, HTTPStatus) else code
        if self.command == "GET" and isinstance(codigo, int) and codigo < 400:
            return
        self.log_message('"%s" %s', self.requestline, codigo)

    def log_message(self, formato, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] {formato % args}\n")


class ServidorTractorgobrrr(ThreadingHTTPServer):
    daemon_threads = True
    # En Windows SO_REUSEADDR deja que dos procesos escuchen en el mismo puerto: se desactiva.
    allow_reuse_address = os.name != "nt"

    def __init__(self, direccion, backend):
        self.backend = backend
        super().__init__(direccion, Manejador)

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], DESCONEXIONES):
            return  # el cliente se desconectó: se ignora en silencio
        super().handle_error(request, client_address)

    def cerrar(self):
        self.backend.cerrar()
        self.server_close()


def crear_servidor(host="127.0.0.1", puerto=8765, hectareas=80):
    """Crea el servidor (ya escuchando); se atiende con `serve_forever()` y se cierra con `cerrar()`."""
    return ServidorTractorgobrrr((host, puerto), Backend(hectareas))
