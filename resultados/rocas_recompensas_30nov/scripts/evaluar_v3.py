"""Evalúa tablas contra las reglas y contra la tabla actual del juego, en corridas pareadas (mismos escenarios, flotas
y semillas), con las rocas fijas y el código de la rama nueva.

Puntaje (lo que premia el premio final): celdas sembradas − 0.1 × tractores × pasos (cobertura y tiempo).

Criterio fijado ANTES de ver resultados (30/11):
  paso 1 (semillas 40000+, 360 pares): de las copias de 3000 a 6000 episodios, la de mayor puntaje contra la actual.
  paso 2 (semillas 50000+, 360 pares): se adopta solo si contra la actual (a) el puntaje es mayor con el IC 95 %
  completo arriba de 0, (b) no quema más (media de la diferencia <= 0 o el IC incluye 0) y no cubre menos (igual),
  y (c) 0 violaciones.

uso: python evaluar_v3.py <worktree> <tabla actual> <semilla0> <salida.csv> <tabla1> [<tabla2> ...]"""
import math
import sys
from pathlib import Path

D, ACTUAL, S0, SALIDA = Path(sys.argv[1]), Path(sys.argv[2]).resolve(), int(sys.argv[3]), Path(sys.argv[4])
# Rutas absolutas: el modelo lee las relativas desde la carpeta del proyecto y, si no la encuentra, juega con una tabla
# vacía (= reglas) sin avisar. Eso invalidó la primera corrida del 30/11 (todas las tablas salieron iguales a las reglas).
TABLAS = [Path(x).resolve() for x in sys.argv[5:]]
for t in [ACTUAL] + TABLAS:
    assert t.exists(), t
sys.path.insert(0, str(D))
LLAVE = ["escenario", "flota.n_tractores", "semilla"]
VIOL = ["colisiones", "entradas_prohibidas", "entradas_fuego", "estancado"]


def ic(d):
    return d.mean(), 1.96 * d.std(ddof=1) / math.sqrt(len(d))


if __name__ == "__main__":
    import pandas as pd
    from siembra.aprendizaje import evaluar
    kw = dict(semillas=20, nucleos=12, semilla0=S0)
    base = evaluar(ruta=ACTUAL, **kw)
    tablas = {"reglas": base[~base.q], "actual": base[base.q]}
    for t in TABLAS:
        tablas[t.stem] = evaluar(ruta=t, con_reglas=False, **kw)
    for df in tablas.values():
        df["puntaje"] = df["n_sembradas"] - 0.1 * df["flota.n_tractores"] * df["T_pasos"]
    pd.concat([df.assign(tabla=n) for n, df in tablas.items()]).to_csv(SALIDA, index=False)
    idx = {n: df.set_index(LLAVE) for n, df in tablas.items()}
    for col in ("puntaje", "area_quemada_ha", "cobertura", "T_h"):
        print(col)
        for n in idx:
            for ref in ("reglas", "actual"):
                if n == ref or (n == "reglas" and ref == "actual"):
                    continue
                m, e = ic((idx[n][col] - idx[ref][col]).dropna())
                print(f"  {n:12s} vs {ref:7s} {m:+11.4f} ± {e:9.4f}")
    print("medias (puntaje, quemado, cobertura, T_h, decisiones distintas a la regla):")
    for n, x in idx.items():
        dist = int(x["q_distintas_regla"].fillna(0).sum()) if n != "reglas" else 0
        dec = int(x["q_decisiones"].fillna(0).sum()) if n != "reglas" else 0
        print(f"  {n:12s} {x['puntaje'].mean():9.1f} {x['area_quemada_ha'].mean():7.2f} {x['cobertura'].mean():.4f} "
              f"{x['T_h'].mean():7.2f}  {dist}/{dec}")
    print("por escenario, puntaje:", "  ".join(idx))
    for esc in sorted(set(tablas["reglas"].escenario)):
        print(f"  {esc:14s}", "  ".join(f"{x.loc[esc]['puntaje'].mean():9.1f}" for x in idx.values()))
    for n, df in tablas.items():
        print("violaciones", n, int(df[VIOL].sum().sum()))
    print("LISTO", flush=True)
