"""Pruebas de lo del 29/11 (tarde): eventos al azar, cambio de implemento cuando falta una labor y el control
remoto (otra persona que manda eventos desde su navegador en la misma red)."""

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

os.environ["TRACTORGOBRRR_Q_JUEGO"] = ""

from servidor import crear_servidor, remoto  # noqa: E402
from siembra.aprendizaje import TablaQ  # noqa: E402
from siembra.config import ErrorConfig, aplicar, cargar_config  # noqa: E402
from siembra.modelo import ModeloSiembra, simular  # noqa: E402


def cfg_m3(**cambios):
    base = {"mecanismo": "M3", "campo.hectareas": 10, "flota.n_tractores": 3, "semilla": 0}
    base.update(cambios)
    return aplicar(cargar_config(), base)


def correr_con_guion(cfg, guion, en_vivo=True, tabla_q=None):
    """Corre el modelo inyectando los eventos de `guion` = {paso: [evento, ...]}."""
    class M(ModeloSiembra):
        def step(self):
            for ev in guion.get(self.t, []):
                self.eventos.inyectar(dict(ev))
            super().step()

    m = M({"cfg": cfg, "detalle": False, "seed": cfg["semilla"]})
    m.en_vivo = en_vivo
    if tabla_q is not None:
        m._tabla_q = tabla_q
    lado = cfg["campo"]["hectareas"] * 10000 / cfg["campo"]["celda_m"] ** 2
    m.run(steps=int(cfg["simulacion"]["max_pasos_factor"] * lado) + 5000, display=False)
    return m


# ------------------------------------------------------------------ configuración
@pytest.mark.parametrize("cambios", [{"eventos.azar.cada_pasos": 0}, {"eventos.azar.peso_incendio": -1},
                                     {"coordinador.cambio_implemento": "si"}, {"coordinador.periodo_implemento": 0},
                                     {"aprendizaje.decisiones": ["implemento", "otra"]}])
def test_validacion_azar_e_implemento(cambios):
    with pytest.raises(ErrorConfig):
        cargar_config(cambios=cambios)


# ------------------------------------------------------------------ eventos al azar
def test_azar_ya_no_saca_rocas_y_sobre_todo_incendios():
    m = correr_con_guion(cfg_m3(**{"campo.hectareas": 20, "flota.n_tractores": 4, "eventos.azar.activo": True,
                                   "eventos.azar.cada_pasos": 40, "eventos.incendio.prob_propagacion": 0.0}), {},
                         en_vivo=False)
    azar = [e for e in m.eventos.inyectados if e.get("origen") == "azar"]
    assert m.resumen["eventos_azar"] == len(azar) > 10
    cuenta = {t: sum(1 for e in azar if e["tipo"] == t) for t in ("roca", "incendio", "avioneta", "falla", "explosion")}
    assert cuenta["roca"] == 0
    assert cuenta["incendio"] > max(cuenta["avioneta"], cuenta["falla"], cuenta["explosion"])
    assert not [r for r in m.eventos.rocas if r["origen"] != "avioneta"]
    assert all(e["aplicado"] for e in azar)
    assert m.resumen["colisiones"] == 0 and m.resumen["entradas_fuego"] == 0


def test_azar_en_pausa_no_saca_nada():
    class M(ModeloSiembra):
        def step(self):
            self.eventos.azar_pausado = True   # como si alguien estuviera conectado mandando eventos
            super().step()

    cfg = cfg_m3(**{"eventos.azar.activo": True, "eventos.azar.cada_pasos": 20})
    m = M({"cfg": cfg, "detalle": False, "seed": 0})
    m.run(steps=4000, display=False)
    assert m.resumen["eventos_azar"] == 0
    assert not [e for e in m.eventos.inyectados if e.get("origen") == "azar"]


def test_avioneta_del_azar_o_remota_se_le_pide_a_unity():
    visto = {}

    class M(ModeloSiembra):
        def setup(self):
            super().setup()
            self.eventos.delegar_avioneta = True   # en vivo con Unity (lo prende el servidor)

        def step(self):
            ev = self.eventos
            if self.t == 2:
                ev.inyectar({"tipo": "avioneta", "x": 10, "y": 20, "origen": "remoto"})
            if self.t == 4:
                visto["pedidos"] = [p["origen"] for p in ev.pedidos]
                visto["restos"] = [r for r in ev.rocas if r["origen"] == "avioneta"]
                # Unity corrió la cinemática y al chocar la manda con "por"
                ev.inyectar({"tipo": "avioneta", "x": 10, "y": 20, "por": "remoto"})
            super().step()

    m = M({"cfg": cfg_m3(), "detalle": False, "seed": 0})
    m.en_vivo = True
    m.run(steps=8, display=False)
    assert visto["pedidos"] == ["remoto"] and not visto["restos"]   # se pidió y todavía no se estrella
    assert [r for r in m.eventos.rocas if r["origen"] == "avioneta"]
    assert m.eventos.pedidos_llegados == 1 and m.eventos.inyectados[-1]["aplicado"]


# ------------------------------------------------------------------ fallas y cambio de implemento
def test_el_ultimo_tractor_no_se_descompone_ni_explota():
    cfg = cfg_m3(**{"flota.n_tractores": 2, "semilla": 3, "eventos.incendio.prob_propagacion": 0.0})
    m = correr_con_guion(cfg, {150: [{"tipo": "explosion", "tractor": "T1"}],
                               1500: [{"tipo": "explosion", "tractor": "T2"}], 1550: [{"tipo": "falla", "tractor": ""}]})
    iny = m.eventos.inyectados
    assert iny[0]["aplicado"]
    assert not iny[1]["aplicado"] and not iny[2]["aplicado"]
    assert "último" in iny[1]["motivo"] and "último" in iny[2]["motivo"]
    assert not m.tractor("T2").destruido


@pytest.mark.parametrize("n,ha,guion", [
    (2, 10, {150: [{"tipo": "explosion", "tractor": "T1"}]}),                               # se queda sola la sembradora
    (2, 20, {400: [{"tipo": "explosion", "tractor": "T2"}]}),                               # se queda solo el surcador
    (3, 10, {150: [{"tipo": "explosion", "tractor": "T1"}], 900: [{"tipo": "explosion", "tractor": ""}]}),
])
def test_si_falta_una_labor_otro_cambia_de_implemento_y_termina(n, ha, guion):
    cfg = cfg_m3(**{"flota.n_tractores": n, "campo.hectareas": ha, "semilla": 3,
                    "eventos.incendio.prob_propagacion": 0.0})
    m = correr_con_guion(cfg, guion)
    r = m.resumen
    assert r["cambios_implemento"] >= 1
    assert r["cobertura"] > 0.95 and not r["estancado"]
    assert r["colisiones"] == 0 and r["entradas_prohibidas"] == 0 and r["entradas_fuego"] == 0
    decisiones = [f for f in m.coordinador.registro if f["evento"] == "implemento"]
    assert decisiones and "cambia a" in decisiones[0]["texto"]


def test_sin_explosiones_no_cambia_nadie():
    r = simular(cfg_m3(**{"eventos.incendio.activo": True, "flota.n_tractores": 4}))["resumen"]
    assert r["cambios_implemento"] == 0


def test_cambio_de_implemento_sin_tabla_es_igual_que_la_regla():
    cfg = cfg_m3(**{"flota.n_tractores": 3, "semilla": 3, "eventos.incendio.prob_propagacion": 0.0})
    guion = {150: [{"tipo": "explosion", "tractor": "T1"}], 900: [{"tipo": "explosion", "tractor": ""}]}

    def huella(m):
        res = {k: v for k, v in m.resumen.items() if k != "tiempo_computo_s" and not k.startswith("q_")}
        return hashlib.sha256(json.dumps(res, sort_keys=True, default=str).encode()).hexdigest()

    reglas = correr_con_guion(cfg, guion)
    todas = ["hilera", "paso", "pipas", "implemento"]
    con_q = correr_con_guion(aplicar(cfg, {"aprendizaje.activo": True, "aprendizaje.decisiones": todas}), guion,
                             tabla_q=TablaQ())
    assert con_q.aprendiz is not None
    assert any(d["decision"] == "implemento" for d in con_q.aprendiz.decisiones)
    assert huella(reglas) == huella(con_q)


def test_tabla_vieja_sin_implemento_y_con_rocas_se_carga(tmp_path):
    ruta = tmp_path / "vieja.json"
    ruta.write_text(json.dumps({"acciones": {"rocas": ["rodear", "quitar"], "pipas": ["nada", "una_mas", "todas"]},
                                "q": {"rocas": {"r|x": [1.0, 2.0]}, "pipas": {"f|x": [0.0, 1.0, 2.0]}},
                                "n": {"rocas": {"r|x": [1, 1]}, "pipas": {"f|x": [1, 1, 1]}}}), encoding="utf-8")
    t = TablaQ.cargar(ruta)
    # la decisión de rocas ya no existe: se ignora; lo demás se carga igual
    assert t.q["implemento"] == {} and "rocas" not in t.q and t.valores("pipas", "f|x") == [0.0, 1.0, 2.0]


# ------------------------------------------------------------------ control remoto
def _pedir(url, datos=None, metodo=None):
    req = urllib.request.Request(url, data=None if datos is None else json.dumps(datos).encode(),
                                 headers={"Content-Type": "application/json"}, method=metodo)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture(scope="module")
def remoto_vivo():
    srv = crear_servidor("127.0.0.1", 0, 10)
    hilo = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    hilo.start()
    viejo = remoto.SALA.codigo
    remoto.SALA.codigo = "2468"
    rem = remoto.arrancar(srv.backend, 0, host="127.0.0.1")
    api = f"http://127.0.0.1:{srv.server_address[1]}"
    base = f"http://127.0.0.1:{rem.server_address[1]}"
    yield api, base
    rem.shutdown()
    rem.server_close()
    srv.shutdown()
    srv.cerrar()
    remoto.SALA.codigo = viejo
    remoto.SALA.url = ""
    remoto.SALA._visto.clear()   # que las demás pruebas no vean a nadie conectado


def test_remoto_pide_codigo_y_sirve_la_pagina(remoto_vivo):
    _, base = remoto_vivo
    assert _pedir(base + "/api/estado?c=0000")[0] == 403
    assert _pedir(base + "/api/estado")[0] == 403
    with urllib.request.urlopen(base + "/") as r:
        assert r.status == 200 and r.headers["Content-Type"].startswith("text/html")
        assert b"control remoto" in r.read()


def test_remoto_manda_eventos_y_pausa_el_azar(remoto_vivo):
    api, base = remoto_vivo
    codigo, sim = _pedir(api + "/api/simulaciones", {"mecanismo": "M3", "n_tractores": 3, "semilla": 2}, "POST")
    assert codigo == 201
    sid = sim["id"]
    _, esc = _pedir(f"{api}/api/simulaciones/{sid}/escena")
    assert esc["remoto"]["codigo"] == "2468" and esc["remoto"]["url"].endswith("?c=2468")
    # "Unity" pide frames para que la simulación en vivo avance
    vistos, alto = [], threading.Event()

    def unity():
        desde = 0
        while not alto.is_set():
            _, fr = _pedir(f"{api}/api/simulaciones/{sid}/frames?desde={desde}&max=50")
            for f in fr.get("frames", []):
                vistos.append(f["m3"])
            if fr.get("frames"):
                desde = fr["hasta"] + 1
            if fr.get("terminada"):
                return
            time.sleep(0.02)

    h = threading.Thread(target=unity, daemon=True)
    h.start()
    try:
        for _ in range(100):
            codigo, est = _pedir(base + "/api/estado?c=2468")
            if est.get("partida") and est["t"] > 20:
                break
            time.sleep(0.05)
        assert est["partida"] and len(est["celdas"]) == est["ancho"] * est["alto"]
        assert [t["id"] for t in est["tractores"]] == ["T1", "T2", "T3"]
        assert _pedir(base + "/api/evento?c=2468", {"tipo": "nuke"}, "POST")[0] == 400
        assert _pedir(base + "/api/evento?c=2468", {"tipo": "incendio", "x": 9999, "y": 5}, "POST")[0] == 400
        assert _pedir(base + "/api/evento?c=2468", {"tipo": "falla", "tractor": "camión"}, "POST")[0] == 400
        # las rocas ya no se pueden mandar: están desde el inicio
        assert _pedir(base + "/api/evento?c=2468", {"tipo": "roca", "x": 5, "y": 20}, "POST")[0] == 400
        codigo, r = _pedir(base + "/api/evento?c=2468", {"tipo": "incendio", "x": 5, "y": 20}, "POST")
        assert codigo == 202 and r["evento"]["origen"] == "remoto"
        assert _pedir(base + "/api/evento?c=2468", {"tipo": "incendio", "x": 8, "y": 25}, "POST")[0] == 429
        for _ in range(100):
            _pedir(base + "/api/estado?c=2468")
            if any(e["origen"] == "remoto" for m in vistos for e in m["inyectados"]):
                break
            time.sleep(0.05)
        iny = [e for m in vistos for e in m["inyectados"] if e["origen"] == "remoto"]
        assert iny and iny[0]["tipo"] == "incendio"
        assert vistos[-1]["remoto"] == 1 and vistos[-1]["azar"] == 0   # con alguien conectado no sale nada al azar
        _, info = _pedir(api + "/api/remoto")
        assert info["activo"] and info["conectados"] >= 1
    finally:
        alto.set()
        _pedir(f"{api}/api/simulaciones/{sid}", metodo="DELETE")
