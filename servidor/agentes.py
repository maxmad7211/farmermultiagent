"""Agentes de escenario del backend: uno por mecanismo de coordinación.

Cada agente arma la configuración de su mecanismo (`cargar_config()` + `aplicar`) y corre la
simulación en vivo en un hilo propio. Los tractores de Unity solo reciben lo que estos publican.
"""

import os
import threading

from siembra.config import aplicar, cargar_config, validar

from .simulacion import CALCULANDO, Simulacion


class AgenteEscenario:
    """Base de los tres agentes de escenario."""

    mecanismo = ""
    tecla = -1
    titulo = ""
    descripcion = ""
    en_vivo = False       # M3: avanza al ritmo de Unity y acepta eventos (POST .../eventos)
    cambios_extra = {}    # cambios a la configuración base propios del escenario

    def __init__(self, hectareas=80):
        self.hectareas = hectareas
        self.simulaciones = 0      # simulaciones lanzadas por este agente
        self._ultima = None        # la simulación más reciente
        self._lock = threading.Lock()

    @property
    def nombre(self):
        return type(self).__name__

    def configurar(self, n_tractores, semilla):
        """Configuración completa (validada) del escenario de este agente."""
        cambios = dict(self.cambios_extra)
        if "aprendizaje.guardar" in cambios:
            # Dónde guarda lo que aprende jugando; TRACTORGOBRRR_Q_JUEGO lo cambia ("" = no guarda; lo usan las pruebas)
            cambios["aprendizaje.guardar"] = os.environ.get("TRACTORGOBRRR_Q_JUEGO", cambios["aprendizaje.guardar"])
            if not cambios["aprendizaje.guardar"]:
                cambios["aprendizaje.modo"] = "usar"
        cfg = aplicar(cargar_config(), {"campo.hectareas": self.hectareas,
                                        "flota.n_tractores": n_tractores,
                                        "mecanismo": self.mecanismo,
                                        "semilla": semilla,
                                        **cambios})
        validar(cfg)
        return cfg

    def lanzar(self, id_sim, n_tractores, semilla):
        """Crea la simulación y la arranca en un hilo; no espera a que termine."""
        sim = Simulacion(id_sim, self, self.configurar(n_tractores, semilla))
        sim.hilo = threading.Thread(target=sim.correr, name=f"{self.nombre}-{id_sim}", daemon=True)
        with self._lock:
            self.simulaciones += 1
            self._ultima = sim
        sim.hilo.start()
        return sim

    @property
    def activa(self):
        """Id de la simulación que este agente está calculando ("" si ninguna)."""
        sim = self._ultima
        if sim is None or sim.cancelada or sim.estado != CALCULANDO:
            return ""
        return sim.id

    def info(self):
        return {"id": self.mecanismo, "nombre": self.nombre, "simulaciones": self.simulaciones,
                "activa": self.activa}

    def escenario(self):
        e = {"id": self.mecanismo, "tecla": self.tecla, "nombre": self.titulo,
             "agente": self.nombre, "descripcion": self.descripcion}
        if self.en_vivo:
            e["en_vivo"] = True   # solo M3 lleva la llave (M0–M2 quedan igual que antes)
        return e


class AgenteFranjas(AgenteEscenario):
    """M0: franjas fijas, sin mensajes."""

    mecanismo = "M0"
    tecla = 0
    titulo = "Franjas fijas"
    descripcion = ("Cada tractor tiene una franja fija de hileras y no envía mensajes. Recarga al "
                   "vaciarse la tolva. Rutas con A* individual y capa reactiva contra colisiones.")


class AgenteContractNet(AgenteEscenario):
    """M1: Contract Net, el depósito subasta las hileras."""

    mecanismo = "M1"
    tecla = 1
    titulo = "Contract Net"
    descripcion = ("El depósito subasta cada hilera con Contract Net (cfp, propose, accept/reject). "
                   "Recarga al vaciarse la tolva. Rutas con A* individual y capa reactiva; si un "
                   "tractor falla, la hilera se reanuncia por tiempo límite.")


class AgenteCooperativo(AgenteEscenario):
    """M2: Contract Net + broadcast + blackboard + Cooperative A*."""

    mecanismo = "M2"
    tecla = 2
    titulo = "Contract Net + broadcast + blackboard"
    descripcion = ("Subasta de hileras con recarga anticipada: fila de la estación en un blackboard y "
                   "avisos por broadcast. Rutas con Cooperative A* con ventana (tabla de reservas); "
                   "una falla se anuncia por broadcast y la hilera se reanuncia de inmediato.")


class AgenteCoordinador(AgenteEscenario):
    """M3: M2 + coordinador supervisor; tractores y coordinador deciden con lo que aprendieron (Q-learning)."""

    mecanismo = "M3"
    tecla = 3
    titulo = "Coordinador supervisor + Q-learning"
    descripcion = ("M2 más un coordinador que vigila el campo desde arriba: confirma o descarta reportes, marca "
                   "zonas prohibidas y manda la pipa o la grúa con una subasta urgente. Tractores y coordinador "
                   "deciden con Q-learning: esperar a que apaguen el fuego, rodear o soltar la hilera, quitarse "
                   "del camino de la pipa y la grúa y cuántas pipas mandar. El campo trae de 1 a 12 rocas fijas "
                   "desde el inicio, que nadie quita: las hileras se planean alrededor. Si explotan todos los de una "
                   "labor, otro cambia de implemento. En vivo: acepta los eventos de Unity y de otra persona "
                   "conectada desde su navegador (fuego, avioneta, tractor descompuesto o que explota); si no hay "
                   "nadie conectado, salen al azar.")
    en_vivo = True
    # Usa lo aprendido y sigue aprendiendo en cada partida (poca exploración); lo guarda aparte de la tabla entrenada
    cambios_extra = {"aprendizaje.activo": True, "aprendizaje.modo": "aprender", "aprendizaje.epsilon": 0.03,
                     "aprendizaje.guardar": "config/q_m3_juego.json",
                     # Eventos al azar mientras nadie esté conectado desde su navegador (servidor/remoto.py):
                     # sobre todo incendios; menos, avionetas y fallas. No hay horario: en cada paso hay 1/cada_pasos
                     # de probabilidad de que salga uno. Pedido del usuario (30/11): 1/2200 por paso (~3.7 min de
                     # juego en promedio, pero pueden salir dos seguidos o ninguno en mucho rato). Antes: 1/400 con
                     # rocas (55 % de los eventos) y 1/890 sin ellas
                     "eventos.azar.activo": True, "eventos.azar.cada_pasos": 2200,
                     "eventos.azar.peso_incendio": 0.20, "eventos.azar.peso_avioneta": 0.09,
                     "eventos.azar.peso_falla": 0.10, "eventos.azar.peso_explosion": 0.06,
                     # Pedido del usuario (30/11): de 1 a 12 rocas fijas desde el inicio, en lugares al azar
                     "eventos.rocas.activo": True,
                     # En el juego el usuario prende varios incendios a la vez (fuego, avioneta, explosión): con la
                     # propagación de los experimentos (0.02) ardía medio campo (~44 de 80 ha). Con 0.015 el fuego se
                     # ve crecer y el coordinador alcanza a contenerlo (~6 ha, cobertura 92 %). Experimentos y
                     # entrenamiento siguen con 0.02.
                     "eventos.incendio.prob_propagacion": 0.015}


AGENTES = (AgenteFranjas, AgenteContractNet, AgenteCooperativo, AgenteCoordinador)
