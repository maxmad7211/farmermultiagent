"""Backend HTTP de Tractorgobrrr: corre la simulación `siembra` paso a paso y la publica para Unity.

Arranque: `python -m servidor [--host 127.0.0.1] [--puerto 8765] [--hectareas 80]`.
Rutas y formato: sección 6 de CONTRATO.md del proyecto de Unity (resumen en el README).
"""

from .agentes import AgenteContractNet, AgenteCooperativo, AgenteEscenario, AgenteFranjas
from .api import Backend, ServidorTractorgobrrr, crear_servidor
from .simulacion import ModeloEnVivo, Simulacion

__all__ = ["AgenteEscenario", "AgenteFranjas", "AgenteContractNet", "AgenteCooperativo",
           "Backend", "ServidorTractorgobrrr", "crear_servidor", "ModeloEnVivo", "Simulacion"]
