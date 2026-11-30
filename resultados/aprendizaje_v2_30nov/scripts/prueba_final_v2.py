"""Prueba final (semillas 9000+, que ni el entrenamiento ni la validación usaron): la tabla v2 escogida contra la que
usa el juego (v1, 6500) y contra las reglas, en los 6 escenarios de evaluación (incluida una partida como la del
juego), 2 a 4 tractores, 10 semillas: 180 pares. Diferencias pareadas con IC 95 %.

uso: python prueba_final_v2.py <worktree> <carpeta v2> <tabla 6500>"""
import json
import math
import sys
from pathlib import Path

D, V, BASE = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(D))
LLAVE = ["escenario", "flota.n_tractores", "semilla"]

if __name__ == "__main__":
    from siembra.aprendizaje import evaluar
    el = json.loads((V / "elegida.json").read_text(encoding="utf-8"))
    extra = {"aprendizaje.decisiones": ["hilera", "paso", "pipas", "rocas", "implemento"]} if el["implemento"] else None
    base = evaluar(10, 12, BASE)
    nueva = evaluar(10, 12, el["ruta"], con_reglas=False, extra=extra)
    base.to_csv(V / "final_6500_y_reglas.csv", index=False)
    nueva.to_csv(V / "final_v2.csv", index=False)
    r, b, n = (x.set_index(LLAVE) for x in (base[~base.q], base[base.q], nueva))
    print(f"tabla escogida: {el['tabla']} ({el['ruta']}), implemento {el['implemento']}")
    for col in ("cobertura", "area_quemada_ha", "costo_ha", "T_h", "estorbos_emergencia"):
        for nombre, x, y in (("6500 vs reglas", b, r), ("v2 vs reglas", n, r), ("v2 vs 6500", n, b)):
            d = (x[col] - y[col]).dropna()
            print(f"{col:20s} {nombre:15s} {d.mean():+10.4f} ± {1.96 * d.std(ddof=1) / math.sqrt(len(d)):9.4f} (n={len(d)})")
    print("media reglas / 6500 / v2:")
    for col in ("cobertura", "area_quemada_ha", "costo_ha", "T_h"):
        print(f"  {col:18s} {r[col].mean():10.3f} {b[col].mean():10.3f} {n[col].mean():10.3f}")
    viol = ["colisiones", "entradas_prohibidas", "entradas_fuego", "estancado"]
    print("violaciones 6500:", {v: int(base[base.q][v].sum()) for v in viol})
    print("violaciones v2:  ", {v: int(nueva[v].sum()) for v in viol})
    print("por escenario (cobertura reglas/6500/v2 | quemado reglas/6500/v2):")
    for esc in sorted(set(base.escenario)):
        print(f"  {esc:14s} {r.loc[esc]['cobertura'].mean():.3f} {b.loc[esc]['cobertura'].mean():.3f} "
              f"{n.loc[esc]['cobertura'].mean():.3f} | {r.loc[esc]['area_quemada_ha'].mean():6.2f} "
              f"{b.loc[esc]['area_quemada_ha'].mean():6.2f} {n.loc[esc]['area_quemada_ha'].mean():6.2f}")
    print("decisiones en las que v2 se apartó de la regla:", int(nueva["q_distintas_regla"].sum()),
          "de", int(nueva["q_decisiones"].sum()))
    print("LISTO", flush=True)
