"""Revisa que cada tabla de verdad se use: cuántas decisiones toma distintas de la regla en 2 corridas."""
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
if __name__ == "__main__":
    from siembra.aprendizaje import evaluar, ESCENARIOS_EVAL
    esc = {k: ESCENARIOS_EVAL[k] for k in ("incendio_20ha", "juego_80ha")}
    for t in sys.argv[2:]:
        df = evaluar(semillas=2, nucleos=4, ruta=Path(t).resolve(), flotas=(3,), escenarios=esc, semilla0=123,
                     con_reglas=False)
        print(t, "distintas", int(df.q_distintas_regla.sum()), "de", int(df.q_decisiones.sum()), flush=True)
