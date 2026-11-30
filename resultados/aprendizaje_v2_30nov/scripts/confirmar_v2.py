"""Comparación grande en semillas nuevas (20000+, 20 por escenario y flota = 360 pares): reglas, la 6500 del juego y
las tablas v2 finales. La validación de 4 semillas resultó demasiado ruidosa para escoger.

uso: python confirmar_v2.py <worktree> <carpeta v2> <tabla 6500> [semillas=20]"""
import math
import sys
from pathlib import Path

D, V, BASE = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
SEMILLAS = int(sys.argv[4]) if len(sys.argv) > 4 else 20
sys.path.insert(0, str(D))
LLAVE = ["escenario", "flota.n_tractores", "semilla"]

if __name__ == "__main__":
    import pandas as pd
    from siembra.aprendizaje import evaluar
    kw = dict(semillas=SEMILLAS, nucleos=12, semilla0=20000)
    todo = evaluar(ruta=BASE, **kw)
    tablas = {"reglas": todo[~todo.q], "6500": todo[todo.q]}
    for nombre in ("A_ep5000", "B_ep5000", "A_ep1056"):
        var, ep = nombre.split("_")
        tablas[nombre] = evaluar(ruta=V / var / f"q_{ep}.json", con_reglas=False, **kw)
    pd.concat([df.assign(tabla=n) for n, df in tablas.items()]).to_csv(V / "confirmacion.csv", index=False)
    idx = {n: df.set_index(LLAVE) for n, df in tablas.items()}
    for col in ("area_quemada_ha", "cobertura", "costo_ha", "T_h"):
        print(col)
        for n in idx:
            for ref in ("reglas", "6500"):
                if n == ref or (n == "reglas" and ref == "6500"):
                    continue
                d = (idx[n][col] - idx[ref][col]).dropna()
                print(f"  {n:9s} vs {ref:6s} {d.mean():+10.4f} ± {1.96 * d.std(ddof=1) / math.sqrt(len(d)):9.4f} (n={len(d)})")
    print("medias:")
    for n, x in idx.items():
        print(f"  {n:9s} quemado {x['area_quemada_ha'].mean():6.2f}  cobertura {x['cobertura'].mean():.4f}")
    print("por escenario, quemado (ha):", "  ".join(idx))
    for esc in sorted(set(tablas["reglas"].escenario)):
        print(f"  {esc:14s}", "  ".join(f"{x.loc[esc]['area_quemada_ha'].mean():6.2f}" for x in idx.values()))
    viol = ["colisiones", "entradas_prohibidas", "entradas_fuego", "estancado"]
    for n, df in tablas.items():
        print("violaciones", n, int(df[viol].sum().sum()))
    print("LISTO", flush=True)
