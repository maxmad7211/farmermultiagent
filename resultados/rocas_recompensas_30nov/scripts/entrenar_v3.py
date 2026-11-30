"""Entrena una tabla v2 desde cero con las recompensas nuevas (fuego cerca de los tractores y premio final contra las
reglas) y las rocas fijas desde el inicio. Guarda una copia cada 1000 episodios.

uso: python entrenar_v3.py <worktree> <salida> [episodios=6000] [nucleos=12]"""
import sys
from pathlib import Path

D, SALIDA = Path(sys.argv[1]), Path(sys.argv[2])
EPISODIOS = int(sys.argv[3]) if len(sys.argv) > 3 else 6000
NUCLEOS = int(sys.argv[4]) if len(sys.argv) > 4 else 12
sys.path.insert(0, str(D))

if __name__ == "__main__":
    from siembra.aprendizaje import entrenar
    SALIDA.mkdir(parents=True, exist_ok=True)
    entrenar(EPISODIOS, nucleos=NUCLEOS, semilla=31, salida=SALIDA / "q.json", eps0=0.35, eps1=0.05, bloque=96,
             meta={}, curva=SALIDA / "curva.csv", evaluar_cada=1000, guardar_cada=1000)
    print("LISTO", flush=True)
