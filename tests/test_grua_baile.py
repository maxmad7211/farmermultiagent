"""La grúa no va y viene cuando el fuego y la zona prohibida encierran las celdas junto al tractor descompuesto.

El usuario lo vio en el juego el 30/11 al explotar un tractor. Caso exacto: partida del juego (80 ha, 4 tractores,
semilla 8, con las reglas), T3 explota en t=963. T4 lleva la grúa y llega junto a los restos, que arden alrededor, en
t≈1122. Antes del arreglo (`_alcanzables` en siembra/coordinador.py) iba y venía entre [35,43] y [35,42] ~30 pasos
hasta que la pipa abría paso.
"""

import os
from pathlib import Path

os.environ["TRACTORGOBRRR_Q_JUEGO"] = ""

from servidor.agentes import AgenteCoordinador  # noqa: E402
from siembra.modelo import ModeloSiembra  # noqa: E402

RAIZ = Path(__file__).resolve().parents[1]


def _reversas_de_la_grua(semilla=8, victima="T3", t_evento=963, hasta=1200):
    cfg = AgenteCoordinador().configurar(4, semilla)
    # Con las reglas (tabla que no existe = vacía): pasa igual con la tabla B
    cfg["aprendizaje"].update({"tabla": str(RAIZ / "config" / "__no_existe__.json"), "modo": "usar", "guardar": ""})
    lado = cfg["campo"]["hectareas"] * 10000 / cfg["campo"]["celda_m"] ** 2
    m = ModeloSiembra({"cfg": cfg, "detalle": False, "seed": cfg["semilla"]})
    m.en_vivo = True
    m.sim_setup(steps=int(cfg["simulacion"]["max_pasos_factor"] * lado) + 5000)
    m.eventos.azar_pausado = True          # como con alguien conectado: el evento lo mandamos aquí
    while m.running and m.t < t_evento:
        m.sim_step()
    m.eventos.inyectar({"tipo": "explosion", "tractor": victima, "origen": "remoto"})
    pos = {}
    while m.running and m.t < hasta:
        m.sim_step()
        for tr in m.orden:
            mi = getattr(tr, "mision", None)
            if mi and mi.get("remolcado") and mi.get("fase") == "ir":
                pos.setdefault(tr.nombre, []).append(tr.pos)
    reversas = {n: sum(1 for i in range(2, len(p)) if p[i] == p[i - 2] and p[i] != p[i - 1]) for n, p in pos.items()}
    return reversas


def test_la_grua_espera_en_vez_de_ir_y_venir():
    reversas = _reversas_de_la_grua()
    assert reversas, "ningún tractor fue con la grúa por el que explotó: la prueba no revisa nada"
    assert max(reversas.values()) < 6, f"la grúa va y viene: {reversas}"
