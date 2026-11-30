import math, sys
import pandas as pd
LL = ["escenario", "flota.n_tractores", "semilla"]
csvs = {"40000": "v3/eval_paso1.csv", "50000": "v3/eval_paso2.csv", "60000": "d/escoger_60000.csv", "70000": "d/confirmar_70000.csv"}
d = pd.concat([pd.read_csv(f).assign(juego=k) for k, f in csvs.items()])
d["puntaje"] = d["n_sembradas"] - 0.1 * d["flota.n_tractores"] * d["T_pasos"]
def dif(a, b, juegos):
    x = d[d.juego.isin(juegos)]
    A = x[x.tabla == a].set_index(LL + ["juego"]); B = x[x.tabla == b].set_index(LL + ["juego"])
    out = []
    for c in ("puntaje", "area_quemada_ha", "cobertura", "T_h"):
        v = (A[c] - B[c]).dropna()
        out.append(f"{c} {v.mean():+.3f} ± {1.96 * v.std(ddof=1) / math.sqrt(len(v)):.3f}")
    return f"{a} − {b} ({len(v)} pares): " + " | ".join(out)
print(dif("actual", "reglas", list(csvs)))
print(dif("q_ep4032", "actual", ["50000", "70000"]))
print(dif("q_ep4032", "reglas", ["50000", "70000"]))
print(dif("d_z2_n10", "actual", ["70000"]))
print(dif("d_z2_n10", "reglas", ["70000"]))
x = d[d.escenario == "juego_80ha"].groupby("tabla")[["puntaje", "area_quemada_ha", "cobertura", "T_h"]].mean().round(3)
print("juego_80ha, todas las semillas en que salió cada tabla:\n", x)
