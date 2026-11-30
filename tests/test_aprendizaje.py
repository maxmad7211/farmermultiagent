"""Pruebas del Q-learning de M3 (siembra/aprendizaje.py) y de los eventos nuevos (rocas fijas, eventos inyectados).

Revisan que el aprendizaje no rompa nada: sin tabla, M3 hace exactamente lo mismo que con sus reglas; con acciones al
azar se siguen cumpliendo las reglas de seguridad de la propuesta; la tabla se guarda y se lee; la recompensa de
semi-Markov se descuenta bien; y los eventos que manda Unity se aplican.
"""

import hashlib
import itertools
import json

import pytest

import siembra.aprendizaje as aprendizaje
from siembra.aprendizaje import (ACCIONES, Aprendiz, TablaQ, aplicar_transicion, con_premio_final, entrenar,
                                 premio_final)
from siembra.campo import OBSTACULO
from siembra.config import ErrorConfig, aplicar, cargar_config, parametros_m3
from siembra.modelo import ModeloSiembra, simular

TODO = {"falla.activa": True, "eventos.incendio.activo": True, "eventos.obstaculo_nuevo.activo": True,
        "eventos.rocas.activo": True, "coordinador.tasa_reporte_falso": 0.003,
        "comunicacion.perdida_mensajes": 0.1}


def cfg_m3(**cambios):
    base = {"mecanismo": "M3", "campo.hectareas": 10, "flota.n_tractores": 3, "semilla": 0}
    base.update({k.replace("__", "."): v for k, v in cambios.items()})
    return aplicar(cargar_config(), base)


def huella(r):
    res = {k: v for k, v in r["resumen"].items() if k != "tiempo_computo_s" and not k.startswith("q_")}
    h = hashlib.sha256(json.dumps(res, sort_keys=True, default=str).encode())
    h.update(r["pasos"].to_csv(index=False).encode())
    return h.hexdigest()


# ------------------------------------------------------------------ configuración
def test_pipas_automaticas_segun_el_campo():
    assert parametros_m3(aplicar(cargar_config(), {"campo.hectareas": 20}))["coordinador"]["n_pipas"] == 1
    assert parametros_m3(aplicar(cargar_config(), {"campo.hectareas": 80}))["coordinador"]["n_pipas"] == 3
    assert parametros_m3(aplicar(cargar_config(), {"coordinador.n_pipas": 2}))["coordinador"]["n_pipas"] == 2


@pytest.mark.parametrize("cambios", [{"aprendizaje.modo": "jugar"}, {"aprendizaje.epsilon": 2},
                                     {"aprendizaje.activo": "si"}, {"eventos.rocas.tam_max": 0},
                                     {"eventos.rocas.min_rocas": 5, "eventos.rocas.max_rocas": 2},
                                     {"aprendizaje.decisiones": ["rocas"]}, {"coordinador.n_pipas": 0}])
def test_validacion_aprendizaje_y_rocas(cambios):
    with pytest.raises(ErrorConfig):
        cargar_config(cambios=cambios)


# ------------------------------------------------------------------ paridad con las reglas
@pytest.mark.parametrize("cambios", [
    {"eventos__incendio__activo": True, "flota__n_tractores": 4},
    {**{k.replace(".", "__"): v for k, v in TODO.items()}, "semilla": 1},
])
def test_sin_tabla_es_igual_que_las_reglas(cambios):
    base = cfg_m3(**cambios)
    reglas = simular(base, detalle=True)
    con_q = simular(aplicar(base, {"aprendizaje.activo": True}), detalle=True, tabla_q=TablaQ())
    assert con_q["resumen"]["q_decisiones"] > 0
    assert con_q["resumen"]["q_aprendidas"] == 0
    assert huella(reglas) == huella(con_q)


# ------------------------------------------------------------------ seguridad con acciones al azar
@pytest.mark.parametrize("ha,n,semilla", [(5, 2, 0), (10, 3, 1), (10, 4, 2), (20, 2, 0)])
def test_acciones_al_azar_respetan_las_reglas(ha, n, semilla):
    cfg = aplicar(cargar_config(), {**TODO, "mecanismo": "M3", "campo.hectareas": ha, "flota.n_tractores": n,
                                    "semilla": semilla, "aprendizaje.activo": True, "aprendizaje.modo": "explorar",
                                    "aprendizaje.epsilon": 1.0})
    res = simular(cfg, tabla_q=TablaQ(), devolver_aprendiz=True)
    r = res["resumen"]
    assert r["colisiones"] == 0 and r["intercambios"] == 0
    assert r["entradas_prohibidas"] == 0 and r["entradas_fuego"] == 0
    assert r["reales_descartados"] == 0 and r["reasignadas_ya_hechas"] == 0
    assert not r["estancado"]
    assert r["q_exploradas"] == r["q_decisiones"] > 0
    assert res["_aprendiz"].transiciones


# ------------------------------------------------------------------ tabla y actualización
def test_tabla_guardar_y_cargar(tmp_path):
    t = TablaQ()
    t.actualizar("hilera", "h|fuego|1|f1|t0|d1|e0", 1, -2.0)
    t.actualizar("pipas", "f|t2|c2|m0|l3|d1", 2, 5.0)
    ruta = tmp_path / "q.json"
    t.guardar(ruta)
    u = TablaQ.cargar(ruta)
    assert u.valores("pipas", "f|t2|c2|m0|l3|d1")[2] == pytest.approx(5.0)
    assert u.visitas("hilera", "h|fuego|1|f1|t0|d1|e0") == [0, 1, 0]
    assert TablaQ.cargar(tmp_path / "no_existe.json").q == {d: {} for d in ACCIONES}


def test_mejor_solo_entre_permitidas_y_probadas():
    t = TablaQ()
    s = "p|pipa|d0|s1|b1|trabajando"
    assert t.mejor("paso", s, [0, 1]) is None
    t.actualizar("paso", s, 1, 3.0)
    t.actualizar("paso", s, 0, 1.0)
    assert t.mejor("paso", s, [0, 1]) == 1
    assert t.mejor("paso", s, [0]) == 0


def test_recompensa_semi_markov_descontada():
    t = TablaQ()
    ap = Aprendiz(t, modo="explorar", epsilon=0.0, gamma=0.5)
    ap.decidir(0, "T1", "hilera", "s0", [0, 1, 2], regla=0)
    ap.recompensa("T1", 1.0)
    ap.recompensa("T1", 1.0)
    ap.decidir(2, "T1", "hilera", "s1", [0, 2], regla=2)
    ap.fin_episodio()
    (d1, s1, a1, R1, desc1, s2, perm2, term1, regla2), (_d2, _s, a2, R2, _desc2, _s3, _p, term2, _r) = \
        ap.transiciones
    assert (s1, a1, s2, perm2, term1, regla2) == ("s0", 0, "s1", [0, 2], False, 2)
    assert R1 == pytest.approx(1.0 + 0.5) and desc1 == pytest.approx(0.25)
    assert (a2, R2, term2) == (2, 0.0, True)
    aplicar_transicion(t, ap.transiciones[0])
    assert t.valores("hilera", "s0")[0] == pytest.approx(1.5)


# ------------------------------------------------------------------ método v2 (promedia y escoge con confianza)
def _v2_con(valores_por_accion, decision="paso", s="p|pipa|d0|s1|b1|trabajando", **meta):
    t = TablaQ(meta=meta)
    for a, valores in valores_por_accion.items():
        for v in valores:
            t.actualizar(decision, s, a, v)
    return t, decision, s


def test_v2_promedia_sin_olvidar():
    t, d, s = _v2_con({0: [10.0] * 200 + [0.0] * 20}, omega=1.0)
    # con alfa = 1/n es el promedio de todo (v1, con alfa mínimo 0.05, ya andaría cerca de 6.4)
    assert t.valores(d, s)[0] == pytest.approx(200 * 10.0 / 220)
    assert t._varianza(d, s, 0) == pytest.approx(200 * 100.0 / 220 - (2000 / 220) ** 2, rel=1e-6)


def test_v2_solo_se_aparta_de_la_regla_con_confianza():
    ruido = lambda m, n: [m - 10.0, m + 10.0] * (n // 2)   # media m, desviación 10
    # la otra acción sale apenas mejor pero con mucho ruido: se queda la regla
    t, d, s = _v2_con({0: ruido(0.0, 40), 1: ruido(1.0, 40)})
    assert t.elegir(d, s, [0, 1], regla=0) == (0, True)
    # con z = 0 basta con que el promedio sea mayor
    t, d, s = _v2_con({0: ruido(0.0, 40), 1: ruido(1.0, 40)}, z=0.0)
    assert t.elegir(d, s, [0, 1], regla=0) == (1, True)
    # claramente mejor y con muchas pruebas: se aparta
    t, d, s = _v2_con({0: ruido(0.0, 400), 1: ruido(5.0, 400)})
    assert t.elegir(d, s, [0, 1], regla=0) == (1, True)
    # pocas pruebas de la otra acción (menos de n_min): la regla, sin compararlas
    t, d, s = _v2_con({0: ruido(0.0, 400), 1: ruido(50.0, 6)})
    assert t.elegir(d, s, [0, 1], regla=0) == (0, False)


def test_v2_el_futuro_es_lo_que_haria_no_el_maximo():
    t = TablaQ(meta={"n_min": 1})
    s2 = "p|grua|d1|s1|b0|libre"
    t.actualizar("paso", s2, 0, 1.0)
    for v in (40.0, -30.0, 40.0):
        t.actualizar("paso", s2, 1, v)   # Q mayor que la regla, pero con tanto ruido que no se usaría
    assert t.valores("paso", s2)[1] > t.valores("paso", s2)[0] and t.elegir("paso", s2, [0, 1], 0) == (0, True)
    aplicar_transicion(t, ("paso", "s", 0, 2.0, 0.5, s2, [0, 1], False, 0))
    assert t.valores("paso", "s")[0] == pytest.approx(2.0 + 0.5 * 1.0)   # v1 habría usado el máximo (~16.9)


def test_tablas_viejas_siguen_igual_y_las_nuevas_guardan_su_metodo(tmp_path):
    vieja = tmp_path / "vieja.json"
    vieja.write_text(json.dumps({"meta": {"episodios": 10, "gamma": 0.97},
                                 "q": {"paso": {"s": [1.0, 2.0]}}, "n": {"paso": {"s": [3, 1]}}}), encoding="utf-8")
    v1 = TablaQ.cargar(vieja)
    assert v1.metodo == "v1" and v1.gamma() == 0.97 and v1.horizonte("pipas") == 60
    assert v1.elegir("paso", "s", [0, 1], regla=0) == (1, True)   # la de mayor Q, como antes
    v1.actualizar("paso", "s", 1, 2.0)
    assert v1.valores("paso", "s")[1] == pytest.approx(2.0) and "m2" not in v1.a_dict()
    nueva, d, s = _v2_con({0: [1.0, 3.0]})
    nueva.guardar(tmp_path / "nueva.json")
    u = TablaQ.cargar(tmp_path / "nueva.json")
    assert u.metodo == "v2" and u.gamma() == 0.99 and u.horizonte("pipas") == 400
    assert u.valores(d, s)[0] == pytest.approx(nueva.valores(d, s)[0], abs=1e-4)
    assert u._varianza(d, s, 0) == pytest.approx(nueva._varianza(d, s, 0), abs=1e-3)
    ap = Aprendiz(u)
    assert ap.gamma == 0.99 and ap.horizonte["pipas"] == 400


def test_el_juego_empieza_de_nuevo_si_cambia_la_tabla_entrenada(tmp_path):
    from siembra import aprendizaje
    base, juego = tmp_path / "base.json", tmp_path / "juego.json"
    vieja = TablaQ(meta={"episodios": 10, "entrenada": "antes"})
    vieja.actualizar("paso", "s", 0, 1.0)
    vieja.guardar(base)
    aprendizaje._EN_JUEGO.clear()
    t = aprendizaje.tabla_en_juego(juego, base)
    t.actualizar("paso", "s", 0, 5.0)
    t.guardar(juego)
    aprendizaje._EN_JUEGO.clear()
    assert aprendizaje.tabla_en_juego(juego, base).visitas("paso", "s") == [2, 0]   # sigue con lo suyo
    nueva = TablaQ(meta={"episodios": 20, "entrenada": "despues"})
    nueva.guardar(base)
    aprendizaje._EN_JUEGO.clear()
    aprendizaje._CACHE.clear()
    t = aprendizaje.tabla_en_juego(juego, base)
    assert t.meta["entrenada"] == "despues" and t.visitas("paso", "s") is None
    assert (tmp_path / "juego_anterior.json").exists()
    aprendizaje._EN_JUEGO.clear()


def test_la_partida_del_juego_es_la_del_servidor():
    from servidor.agentes import AgenteCoordinador
    from siembra.aprendizaje import JUEGO
    extra = AgenteCoordinador.cambios_extra
    assert all(extra[k] == v for k, v in JUEGO.items() if k != "campo.hectareas")
    assert JUEGO["campo.hectareas"] == 80


def test_aprender_en_linea_actualiza_la_tabla():
    t = TablaQ()
    ap = Aprendiz(t, modo="aprender", epsilon=0.0)
    ap.decidir(0, "coord", "pipas", "f|x", [1, 2], regla=1)
    ap.recompensa("coord", -10.0, clave="pipas")
    ap.terminar("coord", "pipas")
    assert t.valores("pipas", "f|x")[1] == pytest.approx(-10.0)


# ------------------------------------------------------------------ rocas fijas desde el inicio
class _Graba(ModeloSiembra):
    """Guarda lo que se le manda a Unity de rocas en cada paso."""

    def setup(self):
        super().setup()
        self.rocas_on = {}

    def step(self):
        super().step()
        if self.eventos.activo and self.eventos.cambios["rocas_on"]:
            self.rocas_on[self.t] = list(self.eventos.cambios["rocas_on"])


def test_rocas_fijas_desde_el_inicio_de_1_a_12_y_nadie_las_quita():
    cuantas = []
    for semilla in range(30):
        cfg = cfg_m3(eventos__rocas__activo=True, campo__hectareas=20, semilla=semilla)
        m = ModeloSiembra({"cfg": cfg, "detalle": False, "seed": semilla})
        m.setup()
        cuantas.append(len(m.campo.rocas_inicio))
        for (x, y, w, h, tipo) in m.campo.rocas_inicio:
            assert tipo == "roca" and 1 <= w <= 2 and 1 <= h <= 2
            # al menos 2 celdas de las cabeceras y de los bordes: nunca cierran el paso
            assert x >= 1 and x + w <= m.campo.ancho - 1 and y >= m.campo.y0 + 2 and y + h <= m.campo.y1
    assert min(cuantas) >= 1 and max(cuantas) <= 12 and len(set(cuantas)) >= 5   # al azar, de 1 a 12

    cfg = cfg_m3(eventos__rocas__activo=True, eventos__incendio__activo=True, campo__hectareas=20,
                 flota__n_tractores=3, semilla=5)
    m = _Graba({"cfg": cfg, "detalle": False, "seed": 5})
    m.run(steps=40000, display=False)
    rocas = m.campo.rocas_inicio
    celdas = {(i, j) for (x, y, w, h, _t) in rocas for i in range(x, x + w) for j in range(y, y + h)}
    assert rocas and m.resumen["rocas_total"] == len(rocas)
    # Unity las recibe todas en el primer paso, como "inicio", y nunca más sale ni se quita una roca
    assert list(m.rocas_on) == [1]
    assert {r["tipo"] for r in m.rocas_on[1]} == {"inicio"}
    assert {tuple(c) for r in m.rocas_on[1] for c in r["celdas"]} == celdas
    assert all(m.campo.estado(c) == OBSTACULO for c in celdas)          # siguen ahí al final
    assert all(m.campo.t_surcado[c] < 0 and m.campo.t_sembrado[c] < 0 for c in celdas)   # nadie pasó por ahí
    assert m.resumen["rocas_quitadas"] == 0 and not m.eventos.quitadas
    # no son celdas perdidas: el campo sembrable ya no las cuenta
    assert m.campo.n_trabajo == sum(len(col) for col in m.campo.columnas)
    assert not celdas & m.eventos.perdidas()
    assert not m.resumen["estancado"] and m.resumen["colisiones"] == 0 and m.resumen["cobertura"] > 0.5


def test_sin_rocas_o_fuera_de_m3_no_hay_rocas():
    for cambios in ({"eventos.rocas.activo": False}, {"eventos.rocas.activo": True, "mecanismo": "M2"}):
        m = ModeloSiembra({"cfg": cfg_m3(**{k.replace(".", "__"): v for k, v in cambios.items()}), "detalle": False,
                           "seed": 0})
        m.setup()
        assert m.campo.rocas_inicio == [] and m.campo.obstaculos == []


# ------------------------------------------------------------------ recompensas nuevas
def test_premio_final_contra_las_reglas_y_sin_contarlo_dos_veces():
    con_q = {"n_sembradas": 1050, "T_pasos": 2000}
    reglas = {"n_sembradas": 1000, "T_pasos": 1800}
    # 50 celdas más, pero 200 pasos de más con 3 tractores a 0.1 cada uno = 60
    assert premio_final(con_q, reglas, 3) == pytest.approx(50 - 60)
    assert premio_final(reglas, reglas, 3) == 0
    # Cadena de dos decisiones: la primera sigue con la segunda (descuento 0.8), la segunda termina sin futuro.
    trs = [("hilera", "s1", 0, 5.0, 0.8, "s2", [0, 1, 2], False, 0),
           ("hilera", "s2", 1, 2.0, 0.9, None, None, True, None)]
    con = con_premio_final(trs, 100.0)
    assert con[0][3] == pytest.approx(5.0 + 100.0 * 0.2) and con[1][3] == pytest.approx(2.0 + 100.0)
    # el retorno de la primera (R1 + d1 * R2) sube exactamente el premio, no más
    assert (con[0][3] + 0.8 * con[1][3]) - (5.0 + 0.8 * 2.0) == pytest.approx(100.0)
    assert [t[:3] + t[4:] for t in con] == [t[:3] + t[4:] for t in trs]


def test_los_tractores_pagan_el_fuego_que_tienen_cerca(monkeypatch):
    cfg = cfg_m3(eventos__incendio__activo=True, eventos__incendio__cobertura_disparo=0.1, campo__hectareas=20,
                 flota__n_tractores=4, aprendizaje__activo=True, aprendizaje__modo="explorar",
                 aprendizaje__epsilon=0.0, semilla=1)

    def transiciones(castigo):
        monkeypatch.setattr(aprendizaje, "R_QUEMADA_CERCA", castigo)
        return simular(cfg, tabla_q=TablaQ(), devolver_aprendiz=True)["_aprendiz"].transiciones

    sin, con = transiciones(0.0), transiciones(-1.0)
    assert len(sin) == len(con)   # la recompensa no cambia lo que hacen en la corrida, solo lo que aprenden
    tractores = [(a, b) for a, b in zip(sin, con) if a[0] in ("hilera", "paso")]
    coord = [(a, b) for a, b in zip(sin, con) if a[0] not in ("hilera", "paso")]
    assert tractores and all(b[3] <= a[3] + 1e-9 for a, b in tractores)
    assert any(b[3] < a[3] - 0.5 for a, b in tractores)            # alguno tenía fuego a 5 celdas o menos
    assert all(b[3] == pytest.approx(a[3]) for a, b in coord)       # al coordinador no le cambia nada


# ------------------------------------------------------------------ eventos inyectados (Unity)
class _ConEventos(ModeloSiembra):
    plan = {}

    def step(self):
        for ev in self.plan.get(self.t, []):
            self.eventos.inyectar(ev)
        super().step()


def test_eventos_inyectados_se_aplican():
    cfg = cfg_m3(flota__n_tractores=4, semilla=4, campo__hectareas=20)
    m = _ConEventos({"cfg": cfg, "detalle": False, "seed": 4})
    m.en_vivo = True
    m.plan = {100: [{"tipo": "explosion", "tractor": "T1"}], 200: [{"tipo": "roca", "x": 6, "y": 10, "ancho": 2}],
              300: [{"tipo": "avioneta", "x": 25, "y": 25}], 400: [{"tipo": "incendio", "x": 16, "y": 20}],
              1500: [{"tipo": "falla", "tractor": "T3"}]}
    m.run(steps=20000, display=False)
    aplicados = {e["tipo"]: e for e in m.eventos.inyectados}
    assert set(aplicados) == {"incendio", "roca", "avioneta", "falla", "explosion"}
    # las rocas ya no se pueden poner a media partida: el backend dice por qué
    assert not aplicados["roca"]["aplicado"] and "desde el inicio" in aplicados["roca"]["motivo"]
    assert all(e["aplicado"] for t, e in aplicados.items() if t != "roca")
    assert aplicados["falla"]["tractor"] == "T3"
    destruido = m.tractor(aplicados["explosion"]["tractor"])
    assert destruido.nombre == "T1" and destruido.destruido and m.coordinador.bajas == {"T1"}
    # los restos quedan en la orilla del patio, lejos de la estación
    assert destruido.pos[1] == 0 and abs(destruido.pos[0] - m.campo.deposito[0]) >= 10
    assert any(r["origen"] == "avioneta" for r in m.eventos.rocas)
    # los restos de la avioneta siempre se quitan con la grúa
    avioneta = next(r for r in m.eventos.rocas if r["origen"] == "avioneta")
    assert set(avioneta["celdas"]) <= m.eventos.quitadas
    assert m.resumen["eventos_inyectados"] == 4   # los aplicados (la roca no)
    assert m.resumen["colisiones"] == 0 and not m.resumen["estancado"]


def test_falla_externa_no_se_aplica_si_ya_hay_otra():
    cfg = cfg_m3(flota__n_tractores=4, semilla=5)
    m = _ConEventos({"cfg": cfg, "detalle": False, "seed": 5})
    m.en_vivo = True
    m.plan = {100: [{"tipo": "falla", "tractor": "T1"}], 101: [{"tipo": "falla", "tractor": "T2"}],
              102: [{"tipo": "falla", "tractor": "T9"}]}
    m.run(steps=20000, display=False)
    fallas = [e for e in m.eventos.inyectados if e["tipo"] == "falla"]
    assert [e["aplicado"] for e in fallas] == [True, False, False]
    assert fallas[0]["motivo"] == "" and "sigue descompuesto" in fallas[1]["motivo"]
    assert fallas[2]["motivo"]


# ------------------------------------------------------------------ entrenamiento corto
def test_entrenamiento_corto_llena_la_tabla(tmp_path):
    tabla, filas = entrenar(episodios=4, nucleos=2, semilla=1, salida=tmp_path / "q.json", verbose=False,
                            curva=tmp_path / "curva.csv")
    assert (tmp_path / "q.json").exists() and (tmp_path / "curva.csv").exists()
    assert len(filas) == 4
    assert sum(len(v) for v in tabla.q.values()) > 0
    assert TablaQ.cargar(tmp_path / "q.json").meta["episodios"] == 4


def test_aprender_jugando_guarda_y_sigue(tmp_path):
    base = tmp_path / "base.json"
    TablaQ().guardar(base)
    juego = tmp_path / "juego.json"
    for semilla in (0, 1):
        cfg = cfg_m3(eventos__incendio__activo=True, aprendizaje__activo=True, aprendizaje__modo="aprender",
                     aprendizaje__epsilon=0.2, aprendizaje__tabla=str(base), aprendizaje__guardar=str(juego),
                     semilla=semilla)
        r = simular(cfg)["resumen"]
        assert r["q_decisiones"] > 0 and r["colisiones"] == 0
    guardada = TablaQ.cargar(juego)
    assert guardada.meta["partidas_en_juego"] == 2
    assert sum(len(v) for v in guardada.q.values()) > 0
    assert TablaQ.cargar(base).q == {d: {} for d in ACCIONES}   # la tabla entrenada no se toca


def test_solo_las_decisiones_escogidas_usan_q():
    cfg = cfg_m3(eventos__incendio__activo=True, eventos__rocas__activo=True, aprendizaje__activo=True,
                 aprendizaje__modo="explorar", aprendizaje__epsilon=1.0, aprendizaje__decisiones=["hilera"],
                 flota__n_tractores=4, semilla=3)
    res = simular(cfg, tabla_q=TablaQ(), devolver_aprendiz=True)
    ap = res["_aprendiz"]
    assert ap.decisiones and {d["decision"] for d in ap.decisiones} == {"hilera"}
