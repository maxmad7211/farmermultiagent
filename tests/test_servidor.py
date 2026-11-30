"""Pruebas del backend HTTP para Unity (`servidor/`): rutas, errores y consistencia con `siembra`."""

import hashlib
import json
import math
import queue
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))
# El M3 del servidor sigue aprendiendo y guarda en config/q_m3_juego.json: en las pruebas no se guarda nada
os.environ["TRACTORGOBRRR_Q_JUEGO"] = ""

from servidor import Backend, crear_servidor  # noqa: E402
from servidor.simulacion import sin_nulos  # noqa: E402
from siembra import VERSION_ESQUEMA, telemetria  # noqa: E402
from siembra.config import aplicar, cargar_config  # noqa: E402
from siembra.modelo import COLUMNAS_SERIE, simular  # noqa: E402

HECTAREAS = 10
# struct linger {on, segundos}: u_short en Windows, int en POSIX
LINGER_RST = struct.pack("HH" if os.name == "nt" else "ii", 1, 0)


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------

def _levantar(hectareas):
    srv = crear_servidor("127.0.0.1", 0, hectareas)
    hilo = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    hilo.start()
    return srv, hilo, f"http://127.0.0.1:{srv.server_address[1]}"


def _apagar(srv, hilo):
    srv.shutdown()
    srv.cerrar()
    hilo.join(5)


@pytest.fixture(scope="module")
def servidor():
    srv, hilo, base = _levantar(HECTAREAS)
    yield base, srv
    _apagar(srv, hilo)


@pytest.fixture(scope="module")
def servidor80():
    """Campo de 80 ha: las corridas tardan segundos, así se alcanza a ver una simulación a medias."""
    srv, hilo, base = _levantar(80)
    yield base, srv
    _apagar(srv, hilo)


def _sin_constantes(nombre):
    raise AssertionError(f"la respuesta trae {nombre}")


def _revisar_sin_nulos(obj, donde="$"):
    assert obj is not None, f"null en {donde}"
    if isinstance(obj, dict):
        for k, v in obj.items():
            _revisar_sin_nulos(v, f"{donde}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            _revisar_sin_nulos(v, f"{donde}[{i}]")


def pedir(base, metodo, ruta, cuerpo=None, crudo=None):
    """Hace la petición y devuelve (código, texto, JSON). Revisa que no haya NaN ni null."""
    data = crudo if crudo is not None else (None if cuerpo is None else json.dumps(cuerpo).encode("utf-8"))
    req = urllib.request.Request(base + ruta, data=data, method=metodo)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            codigo, raw, tipo = r.status, r.read(), r.headers.get("Content-Type")
    except urllib.error.HTTPError as e:
        codigo, raw, tipo = e.code, e.read(), e.headers.get("Content-Type")
    assert tipo == "application/json; charset=utf-8"
    texto = raw.decode("utf-8")
    doc = json.loads(texto, parse_constant=_sin_constantes)
    _revisar_sin_nulos(doc)
    return codigo, texto, doc


def correr_en_vivo(base, mecanismo, n, semilla, max_frames=2000):
    """Crea una simulación y lee todos sus frames conforme se publican."""
    codigo, _, alta = pedir(base, "POST", "/api/simulaciones",
                            {"mecanismo": mecanismo, "n_tractores": n, "semilla": semilla})
    assert codigo == 201
    assert set(alta) == {"id", "mecanismo", "n_tractores", "semilla", "estado"}
    assert (alta["mecanismo"], alta["n_tractores"], alta["semilla"]) == (mecanismo, n, semilla)
    assert alta["estado"] in ("calculando", "terminada")
    sid = alta["id"]
    # Al responder el POST la escena ya está lista.
    codigo, _, escena = pedir(base, "GET", f"/api/simulaciones/{sid}/escena")
    assert codigo == 200

    frames, crudos, limite = [], [], time.monotonic() + 180
    while True:
        consulta = f"desde={len(frames)}" + ("" if max_frames is None else f"&max={max_frames}")
        codigo, texto, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?{consulta}")
        assert codigo == 200
        assert list(d) == ["id", "desde", "hasta", "t_calculado", "terminada", "frames"]
        assert d["id"] == sid and d["desde"] == len(frames)
        assert len(d["frames"]) <= (300 if max_frames is None else max_frames)
        if d["frames"]:
            assert d["hasta"] == len(frames) + len(d["frames"]) - 1 == d["frames"][-1]["t"]
            crudos.append((texto, d["frames"]))
        else:
            assert d["hasta"] == -1
        assert d["t_calculado"] >= d["hasta"]
        frames.extend(d["frames"])
        if d["terminada"] and len(frames) == d["t_calculado"] + 1:
            break
        assert time.monotonic() < limite, "la simulación no terminó a tiempo"
        if not d["frames"]:
            time.sleep(0.02)
    codigo, _, estado = pedir(base, "GET", f"/api/simulaciones/{sid}")
    assert codigo == 200
    codigo, _, resumen = pedir(base, "GET", f"/api/simulaciones/{sid}/resumen")
    assert codigo == 200
    return {"id": sid, "escena": escena, "frames": frames, "estado": estado, "resumen": resumen,
            "crudos": crudos}


def _sha256(obj):
    return hashlib.sha256(telemetria.json_canonico(obj).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Rutas informativas
# ---------------------------------------------------------------------------

def test_salud(servidor):
    base, _ = servidor
    codigo, texto, doc = pedir(base, "GET", "/api/salud")
    assert codigo == 200
    assert texto == ('{"ok":true,"servicio":"tractorgobrrr-backend","version_api":"1.0",'
                     f'"version_esquema":"{VERSION_ESQUEMA}","hectareas":{HECTAREAS}}}')


def test_escenarios(servidor):
    base, _ = servidor
    codigo, _, doc = pedir(base, "GET", "/api/escenarios")
    assert codigo == 200
    assert list(doc) == ["hectareas", "n_tractores_defecto", "n_tractores_min", "n_tractores_max",
                         "campo", "escenarios"]
    assert (doc["hectareas"], doc["n_tractores_defecto"], doc["n_tractores_min"],
            doc["n_tractores_max"]) == (HECTAREAS, 4, 1, 4)
    assert doc["campo"] == {"ancho": 32, "alto": 35, "y0": 2, "y1": 33, "celda_m": 10,
                            "deposito": {"x": 16, "y": 0}}
    assert [(e["id"], e["tecla"], e["agente"]) for e in doc["escenarios"]] == [
        ("M0", 0, "AgenteFranjas"), ("M1", 1, "AgenteContractNet"), ("M2", 2, "AgenteCooperativo"),
        ("M3", 3, "AgenteCoordinador")]
    for e in doc["escenarios"]:
        # M0–M2 quedan igual que antes; solo M3 trae "en_vivo"
        llaves = ["id", "tecla", "nombre", "agente", "descripcion"] + (["en_vivo"] if e["id"] == "M3" else [])
        assert list(e) == llaves
        assert e["nombre"] and e["descripcion"]
    assert doc["escenarios"][-1]["en_vivo"] is True


def test_campo_de_80_ha_coincide_con_el_contrato():
    # CONTRATO.md: grid de 89 x 92, trabajo en y = 2..90, depósito en (44, 0)
    assert Backend(80).campo == {"ancho": 89, "alto": 92, "y0": 2, "y1": 90, "celda_m": 10,
                                 "deposito": {"x": 44, "y": 0}}


def test_agentes(servidor):
    base, _ = servidor
    codigo, _, doc = pedir(base, "GET", "/api/agentes")
    assert codigo == 200
    assert [(a["id"], a["nombre"]) for a in doc["agentes"]] == [
        ("M0", "AgenteFranjas"), ("M1", "AgenteContractNet"), ("M2", "AgenteCooperativo"),
        ("M3", "AgenteCoordinador")]
    for a in doc["agentes"]:
        assert list(a) == ["id", "nombre", "simulaciones", "activa"]
        assert isinstance(a["simulaciones"], int) and isinstance(a["activa"], str)


# ---------------------------------------------------------------------------
# Errores
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("ruta", ["/", "/api", "/api/nada", "/api/simulaciones/sim-9999",
                                  "/api/simulaciones/sim-9999/escena", "/api/simulaciones/sim-9999/frames",
                                  "/api/simulaciones/sim-9999/resumen", "/api/simulaciones/sim-9999/otra"])
def test_404(servidor, ruta):
    base, _ = servidor
    codigo, _, doc = pedir(base, "GET", ruta)
    assert codigo == 404 and set(doc) == {"error"} and doc["error"]


def test_404_al_borrar_inexistente(servidor):
    base, _ = servidor
    codigo, _, doc = pedir(base, "DELETE", "/api/simulaciones/sim-9999")
    assert codigo == 404 and doc["error"]


@pytest.mark.parametrize("cuerpo", [
    {"mecanismo": "M4", "n_tractores": 2, "semilla": 0},
    {"mecanismo": "m1", "n_tractores": 2, "semilla": 0},
    {"mecanismo": ["M1"], "n_tractores": 2, "semilla": 0},
    {"n_tractores": 2, "semilla": 0},
    {"mecanismo": "M1", "n_tractores": 0, "semilla": 0},
    {"mecanismo": "M1", "n_tractores": 5, "semilla": 0},
    {"mecanismo": "M1", "n_tractores": "2", "semilla": 0},
    {"mecanismo": "M1", "n_tractores": 2.0, "semilla": 0},
    {"mecanismo": "M1", "n_tractores": True, "semilla": 0},
    {"mecanismo": "M1", "n_tractores": 2, "semilla": -1},
    {"mecanismo": "M1", "n_tractores": 2, "semilla": 1.5},
    {"mecanismo": "M1", "n_tractores": 2, "semilla": "0"},
    {"mecanismo": "M1", "n_tractores": 2, "semilla": False},
    [1, 2, 3],
])
def test_400_validacion(servidor, cuerpo):
    base, _ = servidor
    codigo, _, doc = pedir(base, "POST", "/api/simulaciones", cuerpo)
    assert codigo == 400 and set(doc) == {"error"} and doc["error"]


@pytest.mark.parametrize("crudo", [b"{", b'{"mecanismo": "M1",}', b"no es json", b"\xff\xfe{}",
                                   b'{"mecanismo": "M1", "n_tractores": NaN}'])
def test_400_json_malformado(servidor, crudo):
    base, _ = servidor
    codigo, _, doc = pedir(base, "POST", "/api/simulaciones", crudo=crudo)
    assert codigo == 400 and "JSON" in doc["error"]


def test_405(servidor):
    base, _ = servidor
    codigo, _, doc = pedir(base, "POST", "/api/salud", {})
    assert codigo == 405 and doc["error"]
    codigo, _, _ = pedir(base, "GET", "/api/simulaciones")
    assert codigo == 405
    # Métodos que http.server no soporta: también responden JSON.
    codigo, _, doc = pedir(base, "OPTIONS", "/api/salud")
    assert codigo == 501 and doc["error"]


def test_desconexiones_se_ignoran(servidor, capsys):
    base, srv = servidor
    for error in (ConnectionResetError, BrokenPipeError, ConnectionAbortedError):
        try:
            raise error("el cliente se fue")
        except error:
            srv.handle_error(None, ("127.0.0.1", 0))
    assert capsys.readouterr().err == ""
    # Un cliente que pide frames y cierra sin leer la respuesta no tumba al servidor.
    _, _, alta = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M0", "n_tractores": 4, "semilla": 0})
    puerto = srv.server_address[1]
    for _ in range(5):
        with socket.create_connection(("127.0.0.1", puerto), timeout=5) as s:
            s.sendall(f"GET /api/simulaciones/{alta['id']}/frames?max=2000 HTTP/1.1\r\n"
                      f"Host: x\r\n\r\n".encode())
            s.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, LINGER_RST)  # cierra con RST
    assert pedir(base, "GET", "/api/salud")[0] == 200
    assert pedir(base, "DELETE", f"/api/simulaciones/{alta['id']}")[0] == 200


# ---------------------------------------------------------------------------
# Consistencia con siembra
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mecanismo,n,semilla,max_frames", [
    ("M0", 2, 0, 2000), ("M1", 4, 0, 2000), ("M2", 4, 0, 2000),
    ("M0", 4, 1, None), ("M1", 2, 3, 2000), ("M2", 2, 0, 500),
])
def test_frames_iguales_a_exportar_unity(servidor, tmp_path, mecanismo, n, semilla, max_frames):
    base, _ = servidor
    vivo = correr_en_vivo(base, mecanismo, n, semilla, max_frames)
    frames = vivo["frames"]

    cfg = aplicar(cargar_config(), {"campo.hectareas": HECTAREAS, "flota.n_tractores": n,
                                    "mecanismo": mecanismo, "semilla": semilla})
    res = simular(cfg, detalle=True)
    doc = json.loads(telemetria.exportar_unity(res, tmp_path / "unity.json").read_text(encoding="utf-8"))

    # Un frame por paso, en orden, y los mensajes idénticos (mismo JSON canónico) a exportar_unity.
    assert [f["t"] for f in frames] == list(range(len(frames)))
    assert len(frames) == len(doc["frames"]) == res["resumen"]["pasos_simulados"] + 1
    for f, g in zip(frames, doc["frames"]):
        assert list(f) == ["t", "mensajes", "extra", "celdas", "fipa", "serie"]
        assert f["t"] == g["t"]
        assert ([telemetria.json_canonico(m) for m in f["mensajes"]]
                == [telemetria.json_canonico(m) for m in g["mensajes"]])
        for m in f["mensajes"]:
            assert m["checksum"] == telemetria.checksum_mensaje(m)
            assert m["t"] == f["t"] and m["version"] == VERSION_ESQUEMA
    # En el texto crudo cada mensaje va tal cual su JSON canónico (Unity lo re-canonicaliza).
    texto, lote = vivo["crudos"][0]
    for f in lote[:50]:
        for m in f["mensajes"]:
            assert telemetria.json_canonico(m) in texto

    # extra: diésel, hilera asignada y rol inicial, por agente y en el mismo orden que mensajes.
    pasos = res["pasos"].sort_values(["t", "agente"], kind="stable")
    roles = dict(zip(pasos.loc[pasos["t"] == 0, "agente"], pasos.loc[pasos["t"] == 0, "implemento"]))
    extra = [e for f in frames for e in f["extra"]]
    assert [e["agent_id"] for e in extra] == pasos["agente"].tolist()
    assert [e["tarea_x"] for e in extra] == pasos["tarea_x"].tolist()
    assert [e["diesel"] for e in extra] == pytest.approx(pasos["diesel_frac"].tolist(), abs=5e-5)
    assert all(0.0 <= e["diesel"] <= 1.0 and e["rol"] == roles[e["agent_id"]] for e in extra)

    # celdas: reconstruir t_surcado y t_sembrado con los eventos da los arreglos finales.
    ancho, alto = res["campo"]["ancho"], res["campo"]["alto"]
    t_surc = np.full((ancho, alto), -1, dtype=np.int32)
    t_siem = np.full((ancho, alto), -1, dtype=np.int32)
    for f in frames:
        poses = {(m["pose"]["x"], m["pose"]["y"]): m["pose"]["theta"] for m in f["mensajes"]}
        for c in f["celdas"]:
            assert list(c) == ["x", "y", "tipo", "theta"] and c["tipo"] in (0, 1)
            destino = t_surc if c["tipo"] == 0 else t_siem
            assert destino[c["x"], c["y"]] == -1, "una celda cambió dos veces"
            destino[c["x"], c["y"]] = f["t"]
            assert c["theta"] == poses[(c["x"], c["y"])]  # theta del tractor que la trabajó
    assert np.array_equal(t_surc, res["celdas"]["t_surcado"])
    assert np.array_equal(t_siem, res["celdas"]["t_sembrado"])

    # fipa: los mismos mensajes que res["mensajes"], cada uno en el frame de su t_envio.
    fipa = [m for f in frames for m in f["fipa"]]
    assert len(fipa) == len(res["mensajes"]) == res["resumen"]["mensajes_total"]
    assert all(m["t_envio"] == f["t"] for f in frames for m in f["fipa"])
    esperado = res["mensajes"].to_dict("records")
    for fila in esperado:
        fila["u"] = -1.0 if math.isnan(fila["u"]) else fila["u"]
    assert fipa == esperado
    if mecanismo == "M0":
        assert not fipa
    for m in fipa:
        assert list(m) == list(telemetria.COLUMNAS_MENSAJES)

    # serie: la fila del paso de cada frame.
    serie = res["serie"].to_dict("records")
    assert [{"t": f["t"], **f["serie"]} for f in frames] == serie
    assert list(frames[0]["serie"]) == COLUMNAS_SERIE[1:]

    # Escena
    escena = vivo["escena"]
    assert list(escena) == ["version_esquema", "id", "mecanismo", "agente", "semilla",
                            "version_parametros", "n_tractores", "agentes", "derivados", "escena",
                            "checksum_escena"]
    assert escena["version_esquema"] == VERSION_ESQUEMA and escena["id"] == vivo["id"]
    assert (escena["mecanismo"], escena["semilla"], escena["n_tractores"]) == (mecanismo, semilla, n)
    assert escena["version_parametros"] == cfg["version_parametros"]
    assert escena["agentes"] == [{"agent_id": a, "rol": r} for a, r in roles.items()]
    assert escena["derivados"] == {"paso_s": res["derivados"]["paso_s"],
                                   "pasos_dia": res["derivados"]["pasos_dia"],
                                   "tolva_celdas": res["derivados"]["tolva_celdas"],
                                   "jornada_h": float(cfg["escala_tiempo"]["jornada_h"])}
    assert escena["checksum_escena"] == _sha256(escena["escena"])
    assert escena["escena"] == {k: v for k, v in doc["escena"].items() if k not in ("t_surcado", "t_sembrado")}
    assert escena["escena"]["tipo_base"] == telemetria._plano(res["celdas"]["tipo_base"])

    # Estado y resumen
    estado = vivo["estado"]
    assert list(estado) == ["id", "mecanismo", "agente", "n_tractores", "semilla", "estado", "error",
                            "t_calculado", "terminada", "sembrado_frac", "resumen"]
    assert estado["estado"] == "terminada" and estado["terminada"] is True and estado["error"] == ""
    assert estado["t_calculado"] == len(frames) - 1
    assert estado["agente"] == escena["agente"]
    assert estado["sembrado_frac"] == res["serie"]["sembrado_frac"].iloc[-1]
    assert estado["resumen"] == vivo["resumen"]
    esperado = sin_nulos(telemetria.a_json(res["resumen"]))
    assert set(vivo["resumen"]) == set(esperado)
    for k, v in esperado.items():
        if k != "tiempo_computo_s":
            assert vivo["resumen"][k] == v, k
    assert vivo["resumen"]["tiempo_computo_s"] > 0


def test_rango_de_frames(servidor):
    base, _ = servidor
    vivo = correr_en_vivo(base, "M1", 4, 0)
    sid, total = vivo["id"], len(vivo["frames"])
    codigo, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?desde={total + 10}")
    assert codigo == 200 and d["frames"] == [] and d["hasta"] == -1 and d["t_calculado"] == total - 1
    _, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?desde=10&max=5")
    assert [f["t"] for f in d["frames"]] == [10, 11, 12, 13, 14] and d["hasta"] == 14
    _, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?desde=0&max=100000")
    assert len(d["frames"]) == min(total, 2000)
    _, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?desde=-5&max=3")
    assert d["desde"] == 0 and [f["t"] for f in d["frames"]] == [0, 1, 2]
    _, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames")
    assert d["desde"] == 0 and len(d["frames"]) == min(total, 300)
    for consulta in ("desde=abc", "max=1.5", "desde=0&max=x"):
        codigo, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?{consulta}")
        assert codigo == 400 and d["error"]
    _, _, agentes = pedir(base, "GET", "/api/agentes")
    m1 = next(a for a in agentes["agentes"] if a["id"] == "M1")
    assert m1["simulaciones"] >= 1 and m1["activa"] == ""
    assert pedir(base, "DELETE", f"/api/simulaciones/{sid}") == (200, '{"ok":true}', {"ok": True})
    assert pedir(base, "GET", f"/api/simulaciones/{sid}")[0] == 404


# ---------------------------------------------------------------------------
# Simulación a medias, cancelación y límite de memoria (80 ha)
# ---------------------------------------------------------------------------

def test_resumen_409_y_cancelar(servidor80):
    base, srv = servidor80
    codigo, _, alta = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M1", "n_tractores": 4, "semilla": 0})
    assert codigo == 201
    sid = alta["id"]
    sim = srv.backend.obtener(sid)
    codigo, _, doc = pedir(base, "GET", f"/api/simulaciones/{sid}/resumen")
    assert codigo == 409 and doc["error"]
    _, _, estado = pedir(base, "GET", f"/api/simulaciones/{sid}")
    assert estado["estado"] == "calculando" and estado["terminada"] is False and estado["resumen"] == {}
    assert estado["t_calculado"] >= 0
    _, _, agentes = pedir(base, "GET", "/api/agentes")
    assert next(a for a in agentes["agentes"] if a["id"] == "M1")["activa"] == sid
    # La escena de 80 ha coincide con el contrato.
    _, _, escena = pedir(base, "GET", f"/api/simulaciones/{sid}/escena")
    e = escena["escena"]
    assert (e["ancho"], e["alto"], e["y0"], e["y1"], e["deposito"]) == (89, 92, 2, 90, {"x": 44, "y": 0})
    assert len(e["tipo_base"]) == 89 * 92 and escena["checksum_escena"] == _sha256(e)

    assert pedir(base, "DELETE", f"/api/simulaciones/{sid}")[:2] == (200, '{"ok":true}')
    assert pedir(base, "GET", f"/api/simulaciones/{sid}")[0] == 404
    sim.hilo.join(30)
    assert not sim.hilo.is_alive(), "el cálculo siguió después del DELETE"
    assert sim.estado == "error" and sim.error == "cancelada"
    assert sim.pasos_totales == -1  # no llegó al final
    _, _, agentes = pedir(base, "GET", "/api/agentes")
    assert next(a for a in agentes["agentes"] if a["id"] == "M1")["activa"] == ""


def test_maximo_6_simulaciones(servidor80):
    base, srv = servidor80
    ids, sims = [], []
    try:
        for i in range(7):
            codigo, _, alta = pedir(base, "POST", "/api/simulaciones",
                                    {"mecanismo": "M0", "n_tractores": 1 + i % 4, "semilla": i})
            assert codigo == 201
            ids.append(alta["id"])
            sims.append(srv.backend.obtener(alta["id"]))
        assert pedir(base, "GET", f"/api/simulaciones/{ids[0]}")[0] == 404
        assert [s.id for s in srv.backend.simulaciones()] == ids[1:]
        sims[0].hilo.join(30)
        assert not sims[0].hilo.is_alive()
        for sid in ids[1:]:
            assert pedir(base, "GET", f"/api/simulaciones/{sid}")[0] == 200
    finally:
        for sid in ids[1:]:
            pedir(base, "DELETE", f"/api/simulaciones/{sid}")
    for s in sims:
        s.hilo.join(30)
        assert not s.hilo.is_alive()


# ---------------------------------------------------------------------------
# Línea de comandos
# ---------------------------------------------------------------------------

def test_python_m_servidor():
    proc = subprocess.Popen([sys.executable, "-m", "servidor", "--puerto", "0", "--hectareas", str(HECTAREAS)],
                            cwd=RAIZ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    lineas = queue.Queue()
    threading.Thread(target=lambda: lineas.put(proc.stdout.readline()), daemon=True).start()
    try:
        linea = lineas.get(timeout=60).strip()
        prefijo = "Tractorgobrrr backend escuchando en http://127.0.0.1:"
        assert linea.startswith(prefijo), linea
        base = linea[len("Tractorgobrrr backend escuchando en "):]
        codigo, _, doc = pedir(base, "GET", "/api/salud")
        assert codigo == 200 and doc["ok"] is True and doc["hectareas"] == HECTAREAS
    finally:
        proc.terminate()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(10)
        proc.stdout.close()
        proc.stderr.close()


# ---------------------------------------------------------------------------
# M3 en vivo: ritmo, eventos de Unity y frames con "m3"
# ---------------------------------------------------------------------------

def test_eventos_solo_en_vivo_y_validacion(servidor):
    base, _ = servidor
    _, _, m2 = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M2", "n_tractores": 2, "semilla": 0})
    codigo, _, doc = pedir(base, "POST", f"/api/simulaciones/{m2['id']}/eventos", {"tipo": "incendio", "x": 3, "y": 5})
    assert codigo == 409 and "solo M3" in doc["error"]
    _, _, m3 = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M3", "n_tractores": 2, "semilla": 0})
    ruta = f"/api/simulaciones/{m3['id']}/eventos"
    for cuerpo in ({"tipo": "nuke", "x": 1, "y": 1}, {"tipo": "incendio", "x": -1, "y": 3},
                   {"tipo": "roca", "x": 2, "y": 3, "ancho": 9}, {"tipo": "falla", "tractor": 7}, []):
        codigo, _, doc = pedir(base, "POST", ruta, cuerpo)
        assert codigo == 400, cuerpo
    codigo, _, _ = pedir(base, "GET", ruta)
    assert codigo == 405
    codigo, _, doc = pedir(base, "POST", ruta, {"tipo": "incendio", "x": 4, "y": 6})
    assert codigo == 202 and doc["ok"] and doc["t_aplica"] >= 0
    for sid in (m2["id"], m3["id"]):
        pedir(base, "DELETE", f"/api/simulaciones/{sid}")


def test_m3_en_vivo_aplica_eventos_y_va_al_ritmo(servidor):
    base, _ = servidor
    from servidor.simulacion import VENTANA_EN_VIVO
    codigo, _, alta = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M3", "n_tractores": 4, "semilla": 3})
    assert codigo == 201
    sid = alta["id"]
    _, _, escena = pedir(base, "GET", f"/api/simulaciones/{sid}/escena")
    assert escena["en_vivo"] is True
    plan = {150: {"tipo": "incendio", "x": 16, "y": 20}, 250: {"tipo": "roca", "x": 8, "y": 12, "ancho": 2},
            350: {"tipo": "avioneta", "x": 24, "y": 28}, 450: {"tipo": "falla", "tractor": ""}}
    frames, aplicados, mandados, registro = [], [], set(), []
    adelanto, limite, del_azar = 0, time.monotonic() + 240, 0
    while True:
        codigo, _, d = pedir(base, "GET", f"/api/simulaciones/{sid}/frames?desde={len(frames)}&max=40")
        assert codigo == 200
        for f in d["frames"]:
            m = f["m3"]
            assert set(m) >= {"fuego_on", "fuego_off", "rocas_on", "rocas_off", "zona", "zona_cambio", "remolques",
                              "destruidos", "inyectados", "registro"}
            assert len(m["fuego_on"]) % 2 == 0 and len(m["zona"]) % 2 == 0
            # los del azar del juego no cuentan: aquí solo los que manda la prueba
            aplicados += [(f["t"], e) for e in m["inyectados"] if e.get("origen") != "azar"]
            del_azar += sum(1 for e in m["inyectados"] if e.get("origen") == "azar" and e["aplicado"])
            registro += m["registro"]
        frames += d["frames"]
        # en vivo el modelo no se adelanta más de la ventana a lo que ya se pidió
        adelanto = max(adelanto, d["t_calculado"] - len(frames))
        for t_ev, ev in plan.items():
            if len(frames) >= t_ev and t_ev not in mandados:
                codigo, _, r = pedir(base, "POST", f"/api/simulaciones/{sid}/eventos", ev)
                assert codigo == 202
                mandados.add(t_ev)
        if d["terminada"] and len(frames) == d["t_calculado"] + 1:
            break
        assert time.monotonic() < limite, "la simulación M3 no terminó a tiempo"
        if not d["frames"]:
            time.sleep(0.01)
    assert adelanto <= VENTANA_EN_VIVO + 1
    tipos = {e["tipo"]: (t, e) for t, e in aplicados}
    assert set(tipos) == {"incendio", "roca", "avioneta", "falla"}
    # Un evento solo puede quedar sin aplicar si el backend dice por qué (p. ej., ningún tractor se puede descomponer)
    assert all(e["aplicado"] or e["motivo"] for _t, e in aplicados)
    # una roca ya no se puede poner (están desde el inicio); los demás sí se aplican
    assert not tipos["roca"][1]["aplicado"] and "desde el inicio" in tipos["roca"][1]["motivo"]
    assert sum(e["aplicado"] for _t, e in aplicados if e["tipo"] != "roca") >= 2
    for t_ev, ev in plan.items():
        assert t_ev <= tipos[ev["tipo"]][0] <= t_ev + VENTANA_EN_VIVO + 3   # se aplica casi al momento
    assert sum(len(f["m3"]["fuego_on"]) for f in frames) > 0
    # las rocas fijas llegan todas en el primer paso, como "inicio"; después solo restos de avioneta
    assert frames[1]["m3"]["rocas_on"] and {r["tipo"] for r in frames[1]["m3"]["rocas_on"]} == {"inicio"}
    assert all(r["tipo"] == "avioneta" for f in frames[2:] for r in f["m3"]["rocas_on"])
    assert any(f["m3"]["zona_cambio"] for f in frames)
    assert any(x["fuente"] == "coordinador" for x in registro) and any(x["fuente"] == "mundo" for x in registro)
    codigo, _, resumen = pedir(base, "GET", f"/api/simulaciones/{sid}/resumen")
    assert codigo == 200
    assert resumen["eventos_inyectados"] == sum(e["aplicado"] for _t, e in aplicados) + del_azar
    assert resumen["colisiones"] == 0 and resumen["entradas_prohibidas"] == 0 and resumen["entradas_fuego"] == 0
    assert not resumen["estancado"]


def test_m0_m2_sin_campo_m3(servidor):
    base, _ = servidor
    _, _, alta = pedir(base, "POST", "/api/simulaciones", {"mecanismo": "M2", "n_tractores": 2, "semilla": 1})
    _, _, d = pedir(base, "GET", f"/api/simulaciones/{alta['id']}/frames?desde=0&max=5")
    _, _, escena = pedir(base, "GET", f"/api/simulaciones/{alta['id']}/escena")
    assert "en_vivo" not in escena
    assert d["frames"] and all("m3" not in f for f in d["frames"])
    pedir(base, "DELETE", f"/api/simulaciones/{alta['id']}")
