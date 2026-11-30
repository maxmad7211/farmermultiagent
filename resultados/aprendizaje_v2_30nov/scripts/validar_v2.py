"""Escoge la mejor tabla v2 con corridas de validación (semillas 8500+; ni el entrenamiento ni la prueba final las
usan). Evalúa las reglas, la tabla que usa el juego (v1, 6500) y cada copia guardada de las variantes A y B; luego
prueba otros z (confianza) en las dos mejores. Diferencias pareadas contra la de 6500, IC 95 %.

uso: python validar_v2.py <worktree> <carpeta v2> <tabla 6500> [semillas]"""
import json
import math
import sys
from pathlib import Path

D, V, BASE = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
SEMILLAS = int(sys.argv[4]) if len(sys.argv) > 4 else 4
sys.path.insert(0, str(D))
LLAVE = ["escenario", "flota.n_tractores", "semilla"]
COLS = ("cobertura", "area_quemada_ha", "costo_ha", "T_h")


def resumen(nombre, df, ref):
    x, y = df.set_index(LLAVE), ref.set_index(LLAVE)
    fila = {"tabla": nombre}
    for c in COLS:
        d = (x[c] - y[c]).dropna()
        fila[c] = x[c].mean()
        fila[f"d_{c}"] = d.mean()
        fila[f"ic_{c}"] = 1.96 * d.std(ddof=1) / math.sqrt(len(d))
    fila["violaciones"] = int(df[["colisiones", "entradas_prohibidas", "entradas_fuego", "estancado"]].sum().sum())
    fila["q_aprendidas"] = int(df["q_aprendidas"].sum())
    fila["distintas"] = int(df["q_distintas_regla"].fillna(0).sum())
    fila["decisiones"] = int(df["q_decisiones"].fillna(0).sum())
    return fila


def imprimir(f):
    print(f"{f['tabla']:24s} cob {f['cobertura']:.4f} ({f['d_cobertura']:+.4f} ± {f['ic_cobertura']:.4f})  "
          f"quemado {f['area_quemada_ha']:6.2f} ({f['d_area_quemada_ha']:+.2f} ± {f['ic_area_quemada_ha']:.2f})  "
          f"costo {f['d_costo_ha']:+7.0f}  T_h {f['d_T_h']:+.2f}  viol {f['violaciones']}  distintas {f['distintas']}/{f['decisiones']}",
          flush=True)


if __name__ == "__main__":
    import pandas as pd
    from siembra.aprendizaje import TablaQ, evaluar
    kw = dict(semillas=SEMILLAS, nucleos=12, semilla0=8500)
    ref_todo = evaluar(ruta=BASE, **kw)
    reglas, ref = ref_todo[~ref_todo.q], ref_todo[ref_todo.q]
    filas = [resumen("reglas", reglas, ref), resumen("v1_6500 (juego)", ref, ref)]
    for f in filas:
        imprimir(f)
    salidas = {}
    for var in ("A", "B"):
        for ruta in sorted((V / var).glob("q_ep*.json"), key=lambda p: int(p.stem.split("ep")[1])):
            nombre = f"{var}_{ruta.stem.split('_')[1]}"
            df = evaluar(ruta=ruta, con_reglas=False, **kw)
            salidas[nombre] = (ruta, df)
            filas.append(resumen(nombre, df, ref))
            imprimir(filas[-1])
    # Otros z en las dos mejores por cobertura
    mejores = sorted((f for f in filas if f["tabla"] in salidas), key=lambda f: -f["d_cobertura"])[:2]
    for f in mejores:
        ruta = salidas[f["tabla"]][0]
        for z in (0.0, 0.5, 2.0):
            t = TablaQ.cargar(ruta)
            t.meta["z"] = z
            rz = ruta.with_name(f"{ruta.stem}_z{z}.json")
            t.guardar(rz)
            df = evaluar(ruta=rz, con_reglas=False, **kw)
            nombre = f"{f['tabla']}_z{z}"
            salidas[nombre] = (rz, df)
            filas.append(resumen(nombre, df, ref))
            imprimir(filas[-1])
    # La mejor, con la decisión de implemento prendida
    mejor = max((f for f in filas if f["tabla"] in salidas), key=lambda f: f["d_cobertura"])
    ruta = salidas[mejor["tabla"]][0]
    df = evaluar(ruta=ruta, con_reglas=False,
                 extra={"aprendizaje.decisiones": ["hilera", "paso", "pipas", "rocas", "implemento"]}, **kw)
    filas.append(resumen(f"{mejor['tabla']}+implemento", df, ref))
    imprimir(filas[-1])
    pd.DataFrame(filas).to_csv(V / "validacion.csv", index=False)
    mejor = max((f for f in filas if f["tabla"] in salidas or f["tabla"].endswith("+implemento")),
                key=lambda f: f["d_cobertura"])
    elegida = {"tabla": mejor["tabla"], "ruta": str(salidas.get(mejor["tabla"].replace("+implemento", ""))[0]),
               "implemento": mejor["tabla"].endswith("+implemento")}
    (V / "elegida.json").write_text(json.dumps(elegida, indent=1), encoding="utf-8")
    print("ELEGIDA", elegida, flush=True)
