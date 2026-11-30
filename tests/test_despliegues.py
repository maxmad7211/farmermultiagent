"""Pruebas de los despliegues pareados (siembra/despliegues.py): la copia de la partida repite exactamente la original,
la tabla solo se aparta de la regla con confianza y en el juego no se mueve."""

import pytest

from siembra.aprendizaje import ACCIONES, Aprendiz, TablaQ, _ruta_tabla
from siembra.config import aplicar, cargar_config
from siembra.despliegues import _episodio, tabla_de_muestras
from siembra.modelo import simular

PARTIDA = {"campo.hectareas": 5, "flota.n_tractores": 3, "eventos.incendio.activo": True,
           "eventos.incendio.cobertura_disparo": 0.2, "semilla": 4}


def test_la_copia_repite_la_partida_y_mide_cada_accion():
    res = _episodio((PARTIDA, TablaQ().estado_dict(), 3, 1, True))
    assert res["decisiones"] > 0 and res["muestras"]
    # con verificar, cada decisión comparada se jugó también con la misma acción y dio la misma partida
    assert res["revisadas"] == len(res["muestras"])
    for mu in res["muestras"]:
        assert mu["hecha"] == mu["regla"]                     # la política base son las reglas
        acciones = ACCIONES[mu["decision"]]
        assert mu["difs"] and all(0 <= int(a) < len(acciones) and int(a) != mu["hecha"] for a in mu["difs"])


def _muestras(estado, difs, n):
    return [{"decision": "pipas", "estado": estado, "hecha": 1, "regla": 1, "difs": {"2": d}} for d in difs[:n]]


def test_la_tabla_solo_se_aparta_de_la_regla_con_confianza():
    claras = _muestras("f|claro", [10.0 + (i % 3) for i in range(30)], 30)          # "todas" siempre gana ~11
    ruido = _muestras("f|ruido", [(-1) ** i * 100.0 + 2 for i in range(30)], 30)    # en promedio +2 con ruido de 100
    pocas = _muestras("f|pocas", [50.0] * 5, 5)                                     # gana, pero solo 5 veces
    t = tabla_de_muestras(claras + ruido + pocas, z=1.0, n_min=20)
    assert t.metodo == "despliegues"
    assert t.elegir("pipas", "f|claro", [1, 2], 1) == (2, True)
    assert t.elegir("pipas", "f|ruido", [1, 2], 1)[0] == 1
    assert t.elegir("pipas", "f|pocas", [1, 2], 1) == (1, False)
    assert t.valores("pipas", "f|claro")[2] == pytest.approx(11.0, abs=0.1)
    assert t.valores("pipas", "f|claro")[1] == 0.0


def test_en_el_juego_la_tabla_de_despliegues_no_se_mueve(tmp_path):
    t = tabla_de_muestras(_muestras("f|claro", [10.0] * 30, 30), z=1.0, n_min=20)
    ap = Aprendiz(t, modo="aprender", epsilon=1.0)
    assert ap.modo == "usar"
    for _ in range(20):
        assert ap.decidir(0, "coord", "pipas", "f|claro", [1, 2], regla=1) == 2   # no explora
        ap.recompensa("coord", -50.0, clave="pipas")
        ap.terminar("coord", "pipas")
    assert t.valores("pipas", "f|claro") == [0.0, 0.0, 10.0]
    # y así en una partida del juego (aprender y guardar): se carga de disco, juega y la copia del juego no cambia
    base, juego = tmp_path / "base.json", tmp_path / "juego.json"
    t.guardar(base)
    assert TablaQ.cargar(base).metodo == "despliegues"
    cfg = aplicar(cargar_config(), {**PARTIDA, "mecanismo": "M3", "aprendizaje.activo": True,
                                    "aprendizaje.modo": "aprender", "aprendizaje.epsilon": 0.5,
                                    "aprendizaje.tabla": str(base), "aprendizaje.guardar": str(juego)})
    r = simular(cfg)["resumen"]
    assert r["q_decisiones"] > 0 and r["q_exploradas"] == 0 and r["colisiones"] == 0
    assert TablaQ.cargar(juego).q == TablaQ.cargar(base).q


def test_evaluar_no_acepta_una_tabla_que_no_existe(tmp_path, monkeypatch):
    # Una ruta relativa que el modelo no encuentra lo dejaba jugar con las reglas sin avisar (30/11)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(FileNotFoundError):
        _ruta_tabla("no_existe/q.json")
    (tmp_path / "q.json").write_text("{}", encoding="utf-8")
    assert _ruta_tabla("q.json") == (tmp_path / "q.json").resolve()   # relativa a la carpeta actual
    assert _ruta_tabla("config/q_m3.json").is_absolute()      # o a la del proyecto, como la lee el modelo
