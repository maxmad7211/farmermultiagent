"""Control remoto del M3 en vivo: otra persona, desde su navegador en la misma red, ve el campo y escoge dónde
cae una avioneta, empieza un incendio, sale una roca o qué tractor se descompone.

- Escucha en todas las interfaces (0.0.0.0) en su propio puerto (8767 por defecto); la API de Unity sigue solo en
  127.0.0.1. Aquí solo se puede ver el campo y mandar eventos a la partida M3 que está en pantalla.
- Pide un código de 4 dígitos (se ve en el panel del M3 en el juego y en la consola del backend); la liga que
  se comparte ya lo trae: http://<ip>:8767/?c=1234
- Mientras la página esté abierta (pregunta el estado cada medio segundo), los eventos al azar del M3 se pausan:
  los manda la otra persona. Si cierra la página, a los pocos segundos vuelven los del azar.
- Entre un evento y otro hay que esperar `ESPERA_S` segundos (para que no se pueda llenar el campo de golpe).
"""

import json
import os
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

PUERTO_DEFECTO = 8767
ESPERA_S = 3.0           # segundos entre eventos de la otra persona
CONECTADO_S = 4.0        # sin preguntar el estado en este tiempo, ya no cuenta como conectada
MAX_CUERPO = 2048
TIPOS = ("roca", "incendio", "avioneta", "falla", "explosion")
CODIGOS_CELDA = "PCLSEOQ"   # patio, cabecera, libre, surcada, sembrada, obstáculo/roca, quemada (siembra.campo)
PAGINA = Path(__file__).with_name("remoto.html")


def ip_local():
    """La IP de esta PC en la red local (la de la interfaz con la que sale a la red). No manda nada."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.254.254.254", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


class Sala:
    """Quién está conectado y el código de acceso (uno por proceso del backend)."""

    def __init__(self):
        self.codigo = os.environ.get("TRACTORGOBRRR_CODIGO_REMOTO") or f"{secrets.randbelow(10000):04d}"
        self.url = ""             # liga para compartir (vacía si el control remoto no está prendido)
        self._lock = threading.Lock()
        self._visto = {}          # ip -> último momento en que preguntó el estado
        self._ultimo_evento = 0.0
        self.eventos = 0

    def visto(self, ip):
        with self._lock:
            self._visto[ip] = time.monotonic()

    def conectados(self):
        ahora = time.monotonic()
        with self._lock:
            return sorted(ip for ip, t in self._visto.items() if ahora - t < CONECTADO_S)

    def conectado(self):
        return bool(self.conectados())

    def espera(self):
        return max(0.0, ESPERA_S - (time.monotonic() - self._ultimo_evento))

    def tomar_turno(self):
        """True si ya pasó la espera desde el último evento (y lo cuenta)."""
        with self._lock:
            if time.monotonic() - self._ultimo_evento < ESPERA_S:
                return False
            self._ultimo_evento = time.monotonic()
            self.eventos += 1
            return True


SALA = Sala()


# ---------------------------------------------------------------------------
# Lo que ve la otra persona (se arma en el hilo del modelo: siempre consistente)
# ---------------------------------------------------------------------------

def armar_vista(modelo, t):
    campo, ev, co = modelo.campo, modelo.eventos, modelo.coordinador
    est = campo.est
    filas = []
    for y in range(campo.alto):
        filas.append("".join(CODIGOS_CELDA[est[x][y]] if 0 <= est[x][y] < 7 else "O" for x in range(campo.ancho)))
    plano = lambda celdas: [v for c in sorted(celdas) for v in (int(c[0]), int(c[1]))]
    avioneta = [c for r in ev.rocas if r["origen"] == "avioneta" for c in r["celdas"] if c not in ev.quitadas]
    tractores = []
    for tr in modelo.orden:
        tractores.append({"id": tr.nombre, "x": int(tr.pos[0]), "y": int(tr.pos[1]), "impl": tr.implemento,
                          "herr": getattr(tr, "herramienta", None) or "", "estado": tr.estado,
                          "destruido": bool(getattr(tr, "destruido", False)),
                          "fuera": tr.estado == "fuera_servicio"})
    recientes = []
    for e in ev.inyectados[-8:]:
        recientes.append({"t": int(e.get("t", 0)), "tipo": str(e.get("tipo", "")), "x": int(e.get("x", -1) or -1),
                          "y": int(e.get("y", -1) or -1), "tractor": str(e.get("tractor") or ""),
                          "aplicado": bool(e.get("aplicado")), "motivo": str(e.get("motivo") or ""),
                          "origen": str(e.get("origen") or e.get("por") or "unity")})
    return {
        "t": int(t), "ancho": campo.ancho, "alto": campo.alto, "y0": campo.y0, "y1": campo.y1,
        "deposito": [int(campo.deposito[0]), int(campo.deposito[1])],
        "celdas": "".join(filas),
        "fuego": plano(ev.fuego), "zona": plano(co.zona) if co is not None else [],
        "avioneta": plano(avioneta),
        "tractores": tractores,
        "sembrado": round(campo.n_sembradas / max(1, campo.n_trabajo), 4),
        "surcado": round(campo.n_surcadas / max(1, campo.n_trabajo), 4),
        "eventos": recientes,
        "avionetas_en_camino": max(0, len(ev.pedidos) - ev.pedidos_llegados),
        "azar": bool(ev.azar.get("activo")) and not ev.azar_pausado,
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------

class ErrorRemoto(Exception):
    def __init__(self, codigo, mensaje):
        super().__init__(mensaje)
        self.codigo, self.mensaje = codigo, mensaje


def _entero(v):
    return isinstance(v, int) and not isinstance(v, bool)


class ManejadorRemoto(BaseHTTPRequestHandler):
    server_version = "TractorgobrrrRemoto/1.0"
    protocol_version = "HTTP/1.1"
    timeout = 30

    def do_GET(self):
        self._atender("GET")

    def do_POST(self):
        self._atender("POST")

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
            self.close_connection = True

    def _atender(self, metodo):
        url = urlsplit(self.path)
        consulta = parse_qs(url.query)
        try:
            largo = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            largo = -1
        if largo < 0 or largo > MAX_CUERPO:
            self.close_connection = True
            return self._json(413, {"error": "petición demasiado grande"})
        cuerpo = self.rfile.read(largo) if largo else b""
        try:
            if url.path in ("/", "/index.html"):
                if metodo != "GET":
                    raise ErrorRemoto(405, "usa GET")
                return self._pagina()
            if url.path == "/favicon.ico":
                return self._enviar(204, b"", "image/x-icon")
            if not url.path.startswith("/api/"):
                raise ErrorRemoto(404, "no existe")
            if (consulta.get("c") or [""])[-1] != self.server.sala.codigo:
                raise ErrorRemoto(403, "código incorrecto: pídele la liga a quien juega")
            if url.path == "/api/estado" and metodo == "GET":
                return self._json(200, self._estado())
            if url.path == "/api/evento" and metodo == "POST":
                return self._json(202, self._evento(cuerpo))
            raise ErrorRemoto(404, "no existe")
        except ErrorRemoto as e:
            return self._json(e.codigo, {"error": e.mensaje})
        except Exception as e:  # noqa: BLE001
            self.log_error("error en %s %s: %r", metodo, self.path, e)
            return self._json(500, {"error": f"error interno: {type(e).__name__}"})

    # ------------------------------------------------------------------ rutas
    def _sim(self):
        """La partida M3 que Unity tiene en pantalla: la última en vivo que pidió frames hace menos de 15 s."""
        ahora = time.monotonic()
        sims = [s for s in self.server.backend.simulaciones()
                if s.en_vivo and ahora - getattr(s, "visto_unity", 0.0) < 15.0]
        return sims[-1] if sims else None

    def _estado(self):
        sala = self.server.sala
        sala.visto(self.client_address[0])
        sim = self._sim()
        base = {"ok": True, "espera_s": round(sala.espera(), 2), "conectados": len(sala.conectados())}
        if sim is None or getattr(sim, "vista", None) is None:
            return {**base, "partida": False,
                    "mensaje": "Esperando a que quien juega abra el escenario M3 (tecla 3 en el menú)"}
        return {**base, "partida": True, "id": sim.id, "terminada": bool(sim.terminada), **sim.vista}

    def _evento(self, cuerpo):
        sala = self.server.sala
        sala.visto(self.client_address[0])
        try:
            datos = json.loads(cuerpo.decode("utf-8") or "{}")
        except (UnicodeDecodeError, ValueError):
            raise ErrorRemoto(400, "JSON malformado") from None
        if not isinstance(datos, dict) or datos.get("tipo") not in TIPOS:
            raise ErrorRemoto(400, f"tipo debe ser uno de {', '.join(TIPOS)}")
        sim = self._sim()
        if sim is None or sim.terminada:
            raise ErrorRemoto(409, "no hay una partida M3 en curso")
        tipo = datos["tipo"]
        evento = {"tipo": tipo, "origen": "remoto"}
        vista = getattr(sim, "vista", None) or {}
        if tipo in ("roca", "incendio", "avioneta"):
            x, y = datos.get("x"), datos.get("y")
            if not (_entero(x) and _entero(y) and 0 <= x < vista.get("ancho", 10000) and
                    0 <= y < vista.get("alto", 10000)):
                raise ErrorRemoto(400, "x y y deben ser una celda del campo")
            evento.update(x=x, y=y)
            if tipo == "roca":
                for k in ("ancho", "alto"):
                    v = datos.get(k, 1)
                    if not (_entero(v) and 1 <= v <= 3):
                        raise ErrorRemoto(400, f"{k} debe ser 1, 2 o 3")
                    evento[k] = v
        else:
            tractor = datos.get("tractor", "")
            if not (isinstance(tractor, str) and re.fullmatch(r"(T\d{1,2})?", tractor)):
                raise ErrorRemoto(400, "tractor debe ser T1, T2... (o vacío para que escoja el juego)")
            evento["tractor"] = tractor
        if not sala.tomar_turno():
            raise ErrorRemoto(429, f"espera {sala.espera():.1f} s para mandar otro")
        r = sim.inyectar(evento)
        return {"ok": True, "t_aplica": r["t_aplica"], "evento": evento, "espera_s": round(sala.espera(), 2)}

    # ------------------------------------------------------------------ respuestas
    def _pagina(self):
        try:
            datos = PAGINA.read_bytes()
        except OSError:
            raise ErrorRemoto(500, "falta servidor/remoto.html") from None
        self._enviar(200, datos, "text/html; charset=utf-8")

    def _json(self, codigo, obj):
        self._enviar(codigo, json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
                     "application/json; charset=utf-8")

    def _enviar(self, codigo, datos, tipo):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        self.send_header("Content-Length", str(len(datos)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if datos:
            self.wfile.write(datos)

    def log_request(self, code="-", size="-"):
        codigo = getattr(code, "value", code)
        if self.command == "GET" and isinstance(codigo, int) and codigo < 400:
            return
        self.log_message('"%s" %s', self.requestline, codigo)

    def log_message(self, formato, *args):
        sys.stderr.write(f"[{time.strftime('%H:%M:%S')}] remoto {self.client_address[0]}: {formato % args}\n")


class ServidorRemoto(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"

    def __init__(self, direccion, backend, sala):
        self.backend, self.sala = backend, sala
        super().__init__(direccion, ManejadorRemoto)


def arrancar(backend, puerto=PUERTO_DEFECTO, host="0.0.0.0", sala=SALA):
    """Arranca el control remoto en un hilo. Devuelve el servidor (o None si no se pudo escuchar)."""
    try:
        srv = ServidorRemoto((host, puerto), backend, sala)
    except OSError as e:
        print(f"Control remoto apagado: no se pudo escuchar en {host}:{puerto} ({e})", file=sys.stderr, flush=True)
        return None
    puerto = srv.server_address[1]
    sala.url = f"http://{ip_local() if host in ('0.0.0.0', '') else host}:{puerto}/?c={sala.codigo}"
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5}, daemon=True,
                     name="control-remoto").start()
    print(f"Control remoto (misma red): {sala.url}  ·  código {sala.codigo}", flush=True)
    return srv
