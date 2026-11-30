"""Arma las 8 tablas candidatas fijadas en plan_noche.md (z ∈ {0.5, 1, 2, 3} × n_min ∈ {10, 30}) con los datos de los
despliegues y resume qué tanto se apartaría cada una de la regla.

uso: python candidatas_d.py <worktree> <datos.jsonl> <carpeta salida>"""
import sys
from collections import defaultdict
from pathlib import Path

D, DATOS, SALIDA = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
sys.path.insert(0, str(D))
from siembra.aprendizaje import ACCIONES  # noqa: E402
from siembra.despliegues import leer, tabla_de_muestras  # noqa: E402

muestras = leer(DATOS)
SALIDA.mkdir(parents=True, exist_ok=True)
por_dec = defaultdict(int)
for mu in muestras:
    por_dec[mu["decision"]] += 1
print("muestras", len(muestras), dict(por_dec), "episodios", len({mu["episodio"] for mu in muestras}))
for z in (0.5, 1, 2, 3):
    for n_min in (10, 30):
        t = tabla_de_muestras(muestras, z=z, n_min=n_min)
        nombre = f"d_z{z:g}_n{n_min}".replace(".", "p")
        t.guardar(SALIDA / f"{nombre}.json")
        cambios = []
        for dec, estados in t.q.items():
            for s, q in estados.items():
                n = t.n[dec][s]
                regla = max(range(len(q)), key=lambda a: (n[a], -abs(q[a])))   # la que se tomó más (vale 0)
                a, de_tabla = t.elegir(dec, s, [i for i in range(len(q)) if n[i] > 0 or i == regla], regla)
                if a != regla:
                    cambios.append(f"{s}: {ACCIONES[dec][regla]}->{ACCIONES[dec][a]} ({q[a]:+.0f}, n={n[a]})")
        print(f"{nombre}: se aparta en {len(cambios)} estados")
        for c in cambios[:40]:
            print("   ", c)
