"""Entrena una tabla v2 desde cero (variante A: gamma 0.97 y horizontes de antes; B: lo de v2 por defecto)."""
import sys
from pathlib import Path

D, variante, salida = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3])
episodios = int(sys.argv[4]) if len(sys.argv) > 4 else 5000
sys.path.insert(0, str(D))

if __name__ == "__main__":
    from siembra.aprendizaje import HORIZONTE, entrenar
    meta = {"gamma": 0.97, "horizontes": dict(HORIZONTE)} if variante == "A" else {}
    entrenar(episodios, nucleos=6, semilla={"A": 21, "B": 22}[variante], salida=salida / "q.json",
             eps0=0.35, eps1=0.05, bloque=96, meta=meta, curva=salida / "curva.csv", evaluar_cada=1000,
             guardar_cada=1000)
    print("LISTO", flush=True)
