"""`python -m servidor`: arranca el backend HTTP para Unity."""

import argparse
import os
import sys

from siembra.config import ErrorConfig

from .api import crear_servidor


def main(argv=None):
    for flujo in (sys.stdout, sys.stderr):
        try:
            flujo.reconfigure(errors="backslashreplace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="python -m servidor",
                                description="Backend HTTP de Tractorgobrrr (simulación en vivo para Unity).")
    p.add_argument("--host", default="127.0.0.1", help="dirección donde escuchar (por defecto 127.0.0.1)")
    p.add_argument("--puerto", type=int, default=8765, help="puerto (por defecto 8765; 0 = uno libre)")
    p.add_argument("--hectareas", type=float, default=80, help="tamaño del campo en ha (por defecto 80)")
    p.add_argument("--remoto-puerto", type=int, default=None,
                   help="puerto del control remoto en la red local (por defecto 8767; 0 = apagado). También "
                        "TRACTORGOBRRR_REMOTO_PUERTO")
    p.add_argument("--remoto-host", default="0.0.0.0",
                   help="dónde escucha el control remoto (por defecto 0.0.0.0 = toda la red local)")
    a = p.parse_args(argv)
    hectareas = int(a.hectareas) if float(a.hectareas).is_integer() else a.hectareas
    try:
        servidor = crear_servidor(a.host, a.puerto, hectareas)
    except ErrorConfig as e:
        p.error(str(e))
    except OSError as e:
        print(f"No se pudo escuchar en {a.host}:{a.puerto}: {e}", file=sys.stderr)
        return 1
    puerto = servidor.server_address[1]
    print(f"Tractorgobrrr backend escuchando en http://{a.host}:{puerto}", flush=True)
    from . import remoto
    p_remoto = a.remoto_puerto
    if p_remoto is None:
        try:
            p_remoto = int(os.environ.get("TRACTORGOBRRR_REMOTO_PUERTO", remoto.PUERTO_DEFECTO))
        except ValueError:
            p_remoto = remoto.PUERTO_DEFECTO
    srv_remoto = remoto.arrancar(servidor.backend, p_remoto, host=a.remoto_host) if p_remoto > 0 else None
    try:
        servidor.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        if srv_remoto is not None:
            srv_remoto.shutdown()
            srv_remoto.server_close()
        servidor.cerrar()
    return 0


if __name__ == "__main__":
    sys.exit(main())
