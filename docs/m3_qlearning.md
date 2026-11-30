# M3 que aprende · Q-learning de tractores y coordinador

M3 (docs/m3.md) decide con reglas fijas qué hacer cuando algo cambia en el campo. Aquí se le agrega **Q-learning**: los
tractores y el coordinador aprenden, con experiencia, cómo reaccionar a lo que les estorba. Las reglas de seguridad de
la propuesta siguen siendo reglas, no se aprenden (ver "Seguridad").

Sin tabla aprendida, o en una situación que la tabla nunca vio, M3 hace exactamente lo de siempre: con la tabla vacía
da los mismos resultados que el M3 de reglas, byte por byte (`tests/test_aprendizaje.py`).

## Qué aprende cada quien

| Decisión | Quién | Cuándo decide | Acciones | Regla de siempre |
|---|---|---|---|---|
| `hilera` | cada tractor (tabla compartida) | la siguiente celda de su hilera está en zona prohibida (fuego, su margen, restos de avioneta) | `esperar` a que se despeje, `rodear` (brinca las celdas bloqueadas y sigue con el resto; las brincadas se vuelven a anunciar cuando la hilera termina), `soltar` la hilera para que la tome otro | esperar; soltar si tarda más de 2 largos de hilera |
| `paso` | cada tractor | un vehículo de emergencia (pipa, grúa o remolque) viene a 3 celdas o menos y el tractor está en su camino | `seguir` con lo suyo, `ceder` (se quita a una celda fuera de ese camino y espera 4 pasos) | seguir |
| `pipas` | coordinador | cuando la regla manda pipa: al confirmar un incendio y cuando crece más de `crecimiento_fuego` | `una_mas` (una pipa) o `todas` (una por cada tractor libre) | una |
| `implemento` (apagada por defecto) | coordinador | ya no queda ningún tractor de una labor (explotaron) y el que queda de la otra todavía tiene trabajo suyo | `esperar` a que lo termine, `cambiar` ya de implemento en la estación | si quedan 2 o más de la otra labor, uno cambia ya; si queda uno solo, primero termina lo suyo |

Hasta el 30/11 había una quinta decisión, `rocas` (rodear o quitar una roca que salía). Desde entonces las rocas son
fijas desde el inicio y nadie las quita (ver "Rocas fijas y recompensas nuevas"): ya no hay nada que decidir.

Estados (todo discretizado en pocas cubetas, `siembra/aprendizaje.py`):

- `hilera`: causa (fuego, restos u otra zona), si ya va una pipa en camino, tamaño del fuego, largo del tramo bloqueado, celdas que quedan después del tramo y cuánto lleva esperando.
- `paso`: tipo de emergencia, distancia, salidas libres que tiene el tractor, si la emergencia ya está detenida y qué hace el tractor (trabajando, libre o estacionado).
- `pipas`: tamaño del fuego, cuánto creció desde la última decisión, pipas ya en camino, tractores libres y qué tan lejos está el fuego de la estación.

Una primera versión dejaba al coordinador decidir en cada revisión si mandaba más pipas o ninguna. Aprendió a casi
nunca mandar ayuda (el costo de un tractor distraído se ve en el momento y el beneficio de apagar a tiempo llega
tarde), y en 80 ha se quemaba más que con la regla. Por eso ahora solo decide **cuántas** manda cuando la regla ya
manda: nunca menos que la regla.

## Recompensas

En "celdas de trabajo": una celda trabajada vale +1.

| Concepto | Valor | Para |
|---|---|---|
| cada paso de un tractor | −0.1 (y +1 por celda que trabaja) | `hilera`, `paso` |
| cada paso que un vehículo de emergencia no avanza porque el tractor está en su camino | −1 | `paso` |
| cada celda nueva que alcanza el fuego a 5 celdas (50 m) o menos del tractor (desde el 30/11) | −1 | `hilera`, `paso` |
| cada celda nueva que alcanza el fuego | −1 | `pipas` |
| cada paso de un tractor dedicado a una emergencia (deja de sembrar) | −0.3 | `pipas` |
| **premio final** al entrenar (desde el 30/11): celdas sembradas de más que las reglas en la misma corrida, menos 0.1 por tractor por cada paso de más | lo que dé | todas |

Es Q-learning de semi-Markov: una decisión junta la recompensa descontada (γ = 0.97) de los pasos que siguen hasta la
siguiente decisión del mismo agente (o hasta que la decisión surte todo su efecto: se apagó el fuego o pasa su
horizonte), y se actualiza `Q(s,a) += α (R + γ^k max Q(s',·) − Q(s,a))` con α = max(0.05, 1/n^0.7).
Así aprenden las tablas **v1** (hasta la de 6500 episodios). Desde el 30/11 la tabla del juego es **v2**, que aprende
distinto (ver "Aprendizaje v2"); una tabla guarda su método en `meta.metodo` y las v1 se siguen usando igual que antes.

## Seguridad

Las reglas de la propuesta no se aprenden:

- cada decisión solo escoge entre acciones seguras (por ejemplo, `rodear` solo si quedan celdas después del tramo, `ceder` solo si hay a dónde quitarse, y nunca se espera para siempre);
- el tractor sigue alejándose del fuego antes de cualquier decisión, sus rutas siguen rodeando la zona prohibida y la capa reactiva sigue frenando cualquier entrada peligrosa.

Con acciones totalmente al azar (épsilon = 1) en 160 corridas con todos los eventos juntos: 0 choques, 0 entradas a zona
prohibida o al fuego, 0 reportes reales descartados, 0 trabajo repetido y ninguna corrida estancada.

## Entrenamiento

```bash
python -m siembra.aprendizaje entrenar --episodios 3000            # escribe config/q_m3.json
python -m siembra.aprendizaje entrenar --episodios 1000 --continuar  # sigue con la tabla que ya hay
python -m siembra.aprendizaje evaluar --semillas 10                 # M3 reglas contra M3 + Q (semillas 9000+)
```

Cada episodio es una corrida al azar (5 a 80 ha, 2 a 4 tractores, incendio, rocas, obstáculo, falla, mensajes perdidos y
reportes falsos en distintas combinaciones), con épsilon-greedy de 0.35 a 0.05. Los episodios corren en paralelo por
bloques; el proceso principal aplica las transiciones a la tabla. `evaluar` escribe `resultados/q_m3_evaluacion.csv`,
`resultados/q_m3_politica.csv` (la mejor acción aprendida por estado) y las figuras `q_m3_curva.png` y
`q_m3_comparacion.png`.

Para usar la tabla en una corrida: `aprendizaje.activo = true` (sección `aprendizaje` de `config/parametros.json`). El
servidor para Unity la usa siempre en su escenario M3. Con `aprendizaje.modo = "aprender"` también sigue aprendiendo en
la corrida (actualiza la tabla en memoria).

## Resultados

**Curva de aprendizaje** (`resultados/q_m3_curva.png`, `q_m3_aprendizaje_banco.csv`). Corrida desde cero de 4000
episodios; cada 250 se evalúa la tabla sin explorar en un banco fijo de 15 corridas (incendio en 20 y 40 ha, y todo
junto en 20 ha, con 2 a 4 tractores). Con la tabla vacía es igual a las reglas; a los 250 episodios ya mejora y se queda
mejor el resto del entrenamiento:

| Episodios | Área quemada (ha) | Cobertura | Estorbos a la pipa/grúa |
|---|---|---|---|
| 0 (= reglas) | 6.45 | 0.691 | 0.40 |
| 250 | 4.57 | 0.784 | 0.13 |
| 1000 | 3.65 | 0.829 | 0.27 |
| 2500 | 3.73 | 0.825 | 0.00 |
| 3000–3500 | 3.75–3.82 | 0.821–0.824 | 0.13–0.20 |
| 4000 | 4.90 | 0.768 | 0.13 |

Oscila porque cada punto son 15 corridas con fuego (muy variables) y épsilon sigue explorando.

**Tabla final v1** (6500 episodios: 4000 con el diseño anterior de pipas y 2500 con el actual; fue
`config/q_m3.json` hasta el 30/11, ahora en `resultados/aprendizaje_v2_30nov/q_m3_6500_v1.json`).
Comparada contra la tabla desde cero en 240 corridas que ninguna vio (semillas 9000+), fue la mejor, así que es la que
se usa (la desde cero mejoraba más en su banco de 20–40 ha, pero en 80 ha quemaba 15.2 ha contra 11.8 de las reglas).

M3 con reglas contra M3 con Q-learning, pareado por semilla (240 corridas: incendio 20 ha, incendio 80 ha, rocas 20 ha y
todo junto 20 ha; 2, 3 y 4 tractores; 20 semillas; `resultados/q_m3_evaluacion.csv`, `q_m3_comparacion.png`):

| Métrica | Reglas | Q-learning | Diferencia (IC 95 %) |
|---|---|---|---|
| Área quemada (ha) | 6.12 | 5.66 | −0.45 ± 0.77 |
| Cobertura | 0.800 | 0.816 | +0.015 ± 0.024 |
| Costo por ha ($) | 15,033 | 14,289 | −744 ± 1,195 |
| Tiempo total (h) | 18.40 | 18.62 | +0.22 ± 0.24 |
| Choques, entradas prohibidas o al fuego, estancadas | 0 | 0 | — |

| Escenario | Quemado reglas → Q (ha) | Cobertura reglas → Q | Costo/ha reglas → Q |
|---|---|---|---|
| Incendio 20 ha | 5.66 → 4.79 | 0.72 → 0.76 | 19,963 → 17,883 |
| Incendio 80 ha | 11.83 → 11.08 | 0.85 → 0.86 | 9,491 → 9,042 |
| Rocas 20 ha | 0 → 0 | 0.99 → 0.99 | igual (aprendió a rodear, como la regla) |
| Todo junto 20 ha | 6.99 → 6.79 | 0.64 → 0.65 | 23,802 → 23,355 |

Lectura honesta: con Q-learning M3 quema un poco menos, siembra un poco más y cuesta ~5 % menos por hectárea, a cambio de
~13 minutos más de trabajo; la diferencia va a favor en todos los escenarios con fuego pero cabe dentro del intervalo de
confianza (el fuego varía muchísimo de una semilla a otra). Las reglas de M3 ya eran buenas; lo que se gana es adaptar
la reacción a cada situación sin escribir reglas nuevas, sin perder ninguna garantía de seguridad.

Lo que aprendió (`resultados/q_m3_politica.csv`, la mejor acción por estado):

- **Hilera**: espera cuando ya va una pipa en camino y el tramo bloqueado es corto; rodea cuando quedan muchas celdas
  después del tramo; suelta la hilera cuando el tramo bloqueado es largo o el fuego es grande.
- **Paso**: se quita del camino cuando la pipa o la grúa está pegada y el tractor está libre; sigue trabajando cuando la
  grúa pasa a 2–3 celdas (ella lo rodea).
- **Pipas**: casi siempre manda una; manda todas las libres cuando el fuego es grande o crece rápido lejos de la estación.
- **Rocas**: las rodea (quitar una roca chica tarda más de lo que vale la celda). Los restos de la avioneta sí se quitan
  siempre, por regla (es chatarra en medio del campo).

Una ablación (pareada, 180 corridas por variante) mostró que cada decisión aprendida ayuda poco por separado (hilera y
paso a favor; pipas sola, no) y que juntas es la mejor combinación; por eso se usan las cuatro
(`aprendizaje.decisiones` permite escoger).

**En el juego** el M3 sigue aprendiendo: el servidor usa `aprendizaje.modo = "aprender"` con épsilon 0.03 y guarda lo
aprendido en `config/q_m3_juego.json` al terminar cada partida (la tabla entrenada no se toca; para volver a empezar,
se borra ese archivo). Además, en el juego el fuego se propaga con 0.015 en vez de 0.02: con varios incendios a la vez
(fuego, avioneta y explosión) ardía medio campo (~44 de 80 ha); con 0.015 el fuego se ve crecer y el coordinador alcanza
a contenerlo (~6 ha, cobertura 92 %). Experimentos y entrenamiento usan el 0.02 del equipo.

## Eventos nuevos

- **Rocas fijas** (`eventos.rocas`, desde el 30/11): el campo M3 trae entre `min_rocas` y `max_rocas` (1 a 12) rocas de
  1×1 a `tam_max`×`tam_max` desde el inicio, en lugares al azar (con su propio generador: no cambia ningún otro número
  aleatorio de la corrida), a 2 celdas o más de cabeceras y bordes y con una celda libre entre una y otra. Son
  obstáculos del campo: los tractores las conocen y planean sus hileras alrededor, no cuentan como celdas sembrables y
  **nadie las quita ni las mueve**. A Unity le llegan todas en el primer paso (`rocas_on` con tipo `inicio`). Antes
  (hasta el 29/11) iban saliendo rocas a media corrida y el coordinador decidía si las rodeaba o las quitaba.
- **Quitar los restos de la avioneta**: misión `quitar` con la grúa (`HERRAMIENTA["quitar"] = "grua"`), siempre. Al
  terminar, esas celdas vuelven a ser tierra sin surcar y el gestor reabre sus hileras. Las rocas no se quitan.
- **Eventos desde fuera** (`Eventos.inyectar`, los usa el servidor en vivo para Unity): `incendio` (en una celda),
  `avioneta` (escombros 2×2 + fuego alrededor), `falla` (un tractor se descompone) y `explosion` (se descompone para
  siempre y prende fuego alrededor; la grúa lleva sus restos a la orilla del patio). Una `roca` ya no se aplica: el
  backend contesta que las rocas solo están desde el inicio.

## Servidor para Unity (M3 en vivo)

El escenario M3 (tecla 3) usa la tabla aprendida y de 1 a 12 rocas fijas desde el inicio. Es **en vivo**: el modelo no se adelanta más
de 12 pasos a lo que Unity ya pidió, así un evento del usuario se ve casi al momento, y acepta
`POST /api/simulaciones/{id}/eventos`. Cada frame de M3 trae `m3` con los cambios del fuego y las rocas, la zona
prohibida, los remolques, los tractores destruidos y lo nuevo del registro (incluidas las decisiones de Q-learning con su
motivo). El contrato completo para Unity está en `Tractorgobrrr\M3_Unity_Trabajo\CONTRATO_M3_UNITY.md`. M0, M1 y M2
mandan exactamente lo mismo que antes.

## Eventos al azar, cambio de implemento y control remoto (29/11/2026, tarde)

**Eventos al azar** (`eventos.azar`, apagado en los experimentos; prendido en el juego). *Desde el 30/11 ya no salen
rocas: los pesos son incendio 0.20, avioneta 0.09, falla 0.10 y explosión 0.06, y si ya hay fuego o no se puede
descomponer nadie, no sale nada. La probabilidad por paso fue 1/890 (para que esos salgan igual de seguido que antes) y,
desde la mañana del 30/11, a pedido del usuario, es 1/2200: no hay horario, cada paso tira el dado, así que en promedio
sale uno cada 2200 pasos (~3.7 min de juego), pero pueden salir dos seguidos o ninguno en mucho rato. Lo que sigue es
como quedó el 29/11.* Cada paso, con probabilidad
`1/cada_pasos`, sale un evento escogido con estos pesos: roca 0.55, incendio 0.20, avioneta 0.09, falla 0.10 y
explosión 0.06 en el juego (en `config/parametros.json` el defecto es 0.50 / 0.24 / 0.10 / 0.10 / 0.06 y uno cada
220 pasos). Si ya hay fuego, un incendio, una avioneta o una explosión se vuelve roca. Si no se puede descomponer
ningún tractor, sale una roca en su lugar. El incendio y la avioneta caen a 5 celdas o más de los tractores. En el juego
sale uno cada 400 pasos (unos 40 s): con uno cada 220 salían ~70 por partida y ardía el 20 % del campo; así salen ~35
(16 partidas de 80 ha: cobertura 0.857, 10.9 ha quemadas en promedio, 0 corridas estancadas, 0 violaciones).

**El último tractor no se descompone ni explota** (`falla_externa`): no habría quién lo remolque ni quién termine el campo.

**Cambio de implemento** (`coordinador.cambio_implemento`, cada `periodo_implemento` pasos). Cuando ya explotó algún
tractor y no queda ninguno de una labor (abrir la tierra o sembrar), el coordinador le pide a uno de la otra que vaya a
la estación a cambiar de implemento (`agente.cambio_implemento_min`, el mismo cambio que ya hacía M0 con un solo
tractor, ahora en los dos sentidos). La regla:

- si quedan 2 o más de la otra labor, uno cambia ya (el que esté libre o más cerca de terminar su hilera);
- si queda uno solo, primero termina lo suyo que ya se puede trabajar y luego cambia (cambiar de ida y vuelta cuesta);
- cambia también si su labor no avanza en 150 pasos (por ejemplo, la sembradora espera un surco que ya nadie va a abrir)
  o si lleva 60 pasos sin nada que hacer;
- no cambia si la labor a la que iría tampoco tiene nada que trabajar ahorita, y el mismo tractor no vuelve a cambiar
  en 300 pasos (salvo que su labor ya acabó): sin esto, en el estrés iban y venían (hasta 22 cambios en una corrida).

La corrida no termina mientras falte una labor que alguien puede hacer cambiando. Con un solo tractor que queda, abre lo
que falta, cambia, siembra todo y termina (pruebas: 2 y 3 tractores con 1–3 explosiones, cobertura 0.993–0.998).

La decisión `implemento` (Q-learning: `esperar` o `cambiar`, solo cuando las dos tienen sentido; recompensa: lo que
trabaja toda la flota menos 0.1 por tractor y paso, horizonte 200) existe pero **está apagada por defecto**
(`aprendizaje.decisiones`). Entrenada 1500 episodios con explosiones frecuentes, contra la regla en 108 pares de
corridas que no vio: cobertura −0.018 ± 0.012, +8.0 ± 2.5 h de trabajo y +0.5 ± 0.46 ha quemadas — peor. Dos causas:
(1) un error que ya se corrigió: al escoger `cambiar` la decisión se cerraba con recompensa 0, así que `cambiar` siempre
valía 0; (2) con gamma 0.97 por paso la decisión solo "ve" ~30 pasos y cambiar cuesta tiempo en la estación al
momento y paga mucho después. Para aprenderla bien haría falta otro descuento (por decisión) o una recompensa al final
de la corrida. La tabla y su evaluación están en `resultados/entrenamiento_extra_29nov/`.

**Control remoto** (`servidor/remoto.py` y `servidor/remoto.html`). Otra persona en la misma red abre
`http://<ip-de-esta-pc>:8767/?c=<código>` en su navegador (también en el celular): ve el campo en vivo (tierra, surcos,
siembra, rocas, fuego, zona prohibida, restos de la avioneta y los tractores con su implemento) y escoge dónde empieza
un incendio o dónde se estrella una avioneta (hasta el 29/11 también dónde salía una roca), o qué tractor se descompone o explota (o
que escoja el juego). La nuke no está: solo se activa tecleando NAZI en el juego.

- Escucha en `0.0.0.0:8767` (`--remoto-puerto`, `TRACTORGOBRRR_REMOTO_PUERTO`; 0 = apagado). La API de Unity sigue solo
  en 127.0.0.1. Aquí solo se puede ver el campo y mandar eventos a la partida M3 en pantalla.
- Código de 4 dígitos al azar por cada vez que arranca el backend (`TRACTORGOBRRR_CODIGO_REMOTO` lo fija); sale en la
  consola del backend, en `GET /api/remoto` y en el panel del M3 del juego (tecla L) junto con la liga.
- Entre un evento y otro hay que esperar 3 s; cuerpo de 2 KB máximo; todo se valida (tipo, celda dentro del campo,
  nombre del tractor).
- Mientras la página esté abierta (pregunta el estado cada medio segundo), el azar se pausa: los eventos los manda esa
  persona. A los 4 s de cerrarla vuelve el azar. Cada frame de M3 trae `remoto` (1 = conectada) y `azar`.
- Avioneta: la del azar o la de la otra persona no se aplica en el backend; se le pide a Unity (`m3.pedidos`), que corre
  la cinemática de siempre y al estrellarse la manda con `"por": "remoto"` o `"azar"`. Si otra cinemática ocupa la
  pantalla, Unity reintenta y a los 12 s la manda sin cinemática. Sin Unity (entrenamiento, experimentos) se aplica
  directo.
- Cada evento inyectado trae `origen` (`""`/`unity`, `remoto` o `azar`); Unity avisa en pantalla lo de la otra persona
  y lo del azar (menos las rocas del azar, que son muchas).
- Windows: la primera vez que el backend escucha en la red, el firewall pregunta si deja pasar a Python
  (`C:\Python314\python.exe`, al que llama el `python.exe` del `.venv`). Con la red marcada como Pública, Windows
  bloquea por defecto las conexiones de otros equipos: márquenla como Privada en Configuración > Red e Internet > Wi-Fi.

Pruebas en `tests/test_azar_remoto.py` (17): validación, el azar saca sobre todo rocas, en pausa no saca nada, la avioneta
se le pide a Unity y regresa, el último tractor no se descompone, el cambio de implemento termina el campo en 3 casos, sin
explosiones no cambia nadie, con la tabla vacía el cambio es igual que la regla, una tabla vieja sin `implemento` se
carga, y el control remoto (código, página, eventos, espera de 3 s, pausa del azar y `GET /api/remoto`).

**Más entrenamiento (29/11, tarde).** Desde la tabla de 6500 episodios, +500 (7000) y luego +2500 (9500), con poca
exploración (épsilon 0.15 → 0.03). Contra la de 6500, en los mismos 120 pares de corridas de evaluación: 7000 quedó
igual (quemado +0.06 ± 0.79 ha, cobertura −0.002 ± 0.026) y 9500 peor (quemado +0.61 ± 0.69 ha, cobertura
−0.015 ± 0.028, 1 corrida estancada). Con el alfa mínimo de 0.05 y retornos con mucho ruido (el fuego), seguir
entrenando en los mismos escenarios mueve la tabla sin mejorarla. Se quedó la de 6500 en `config/q_m3.json`; las otras
están en `resultados/entrenamiento_extra_29nov/`.

Otra vuelta, desde la de 7000: +500 episodios (7500, semilla 7500, épsilon 0.15 → 0.03, ya con eventos al azar en el 35 %
de los episodios). Contra la de 6500 en 150 pares (los mismos escenarios más `azar_40ha`): quemado +0.94 ± 1.01 ha,
cobertura −0.018 ± 0.023, costo +866 ± 1,147 $/ha — otra vez no mejora (peor en incendio 80 ha y en azar 40 ha), sin
violaciones de seguridad. Se sigue usando la de 6500 (`comparacion_7500_vs_6500.txt`, `q_m3_7500.json`). Para que más
episodios sí ayuden haría falta cambiar el aprendizaje (alfa que siga bajando, descuento por decisión o evaluar con más
semillas para escoger), no solo correr más. `azar_40ha` es una prueba de estrés a propósito (un evento cada 220 pasos,
explosiones al 0.2 y fuego al 0.02): se quema ~30 de 40 ha con reglas o con Q; en el juego (uno cada 400 pasos y fuego
al 0.015) la cobertura es 0.857.

## Aprendizaje v2 (30/11/2026)

Como más episodios con el método v1 no mejoraban, se cambió **cómo** aprende (`TablaQ` con `meta.metodo = "v2"`):

- **Promedia sin olvidar**: α = 1/n^0.7 sin mínimo (con α ≥ 0.05 la tabla nunca dejaba de moverse con el ruido del
  fuego). Guarda también el segundo momento de cada Q para saber cuánto varía.
- **Solo se aparta de la regla con confianza**: usa la acción aprendida solo si ella y la de la regla tienen al menos
  20 visitas y `Q(a) − Q(regla) − z·EE > 0` (z = 1, EE con el n efectivo de α). Si no, la regla.
- **El futuro es lo que haría, no el máximo**: el objetivo usa el Q de la acción que esa misma política tomaría en s'
  (la regla salvo que haya confianza), no `max Q(s',·)`, que con tanto ruido sobreestima.
- **Ve más lejos**: γ 0.99 y horizonte de 400 pasos para pipas, rocas e implemento.
- **Entrena también como el juego**: 20 % de los episodios son una partida de 80 ha con eventos al azar cada 400 pasos
  (`JUEGO`, también escenario `juego_80ha` en `evaluar`).
- El juego vuelve a empezar su copia (`q_m3_juego.json`) cuando cambia la tabla entrenada; la vieja queda como
  `q_m3_juego_anterior.json`.

Dos variantes de 5000 episodios cada una (6 núcleos cada una, ~2.6 h): **A** con γ 0.97 y los horizontes de antes, **B**
con todo lo anterior. Se guardó una copia cada ~1000 episodios. Para escoger y probar se usaron semillas que el
entrenamiento no usa:

1. Validación (8500+, 72 corridas por tabla) de las 10 copias y de z = 0, 0.5 y 2: escogió A a los 1056 episodios, pero
   esa misma validación ponía a la de 6500 peor que las reglas; 4 semillas por caso fueron muy pocas.
2. Prueba final de la escogida (9000+, 180 pares): igual a las reglas y peor que la de 6500 (+1.25 ± 1.16 ha).
3. Comparación grande (20000+, 360 pares) de las finales A y B: todas empatadas en fuego y cobertura; B la mejor.
4. Confirmación de B, con el criterio fijado antes de correrla (no quemar ni cubrir peor que la de 6500, tardar
   claramente menos, 0 violaciones), en semillas 30000+ (360 pares): la pasó.

Juntando todas las semillas nuevas (`resultados/aprendizaje_v2_30nov/`):

| Diferencia pareada (IC 95 %) | Área quemada (ha) | Cobertura | Costo ($/ha) | Tiempo (h) |
|---|---|---|---|---|
| 6500 (v1) − reglas, 900 pares | +0.06 ± 0.41 | −0.001 ± 0.012 | +43 ± 597 | **+1.36 ± 0.55** |
| B (v2) − reglas, 720 pares | +0.13 ± 0.38 | −0.005 ± 0.013 | +239 ± 635 | −0.17 ± 0.42 |
| B (v2) − 6500 (v1), 720 pares | −0.19 ± 0.43 | +0.001 ± 0.011 | −39 ± 535 | **−1.60 ± 0.61** |

En `juego_80ha` (120 corridas): reglas 21.6 ha quemadas, cobertura 0.719, 76.4 h; 6500 23.2 ha, 0.699, 83.0 h;
B 22.0 ha, 0.714, 75.8 h. Ninguna violación de seguridad con ninguna tabla. B se aparta de la regla en ~10 % de sus
decisiones (la de 6500 en ~20 %).

Lectura honesta: con muchas más semillas, **ninguna tabla le gana a las reglas en fuego ni en cobertura**; la mejora
de la de 6500 que se veía con 240 corridas era ruido, y además tardaba ~1.4 h más por campo. La v2 hace lo mismo que
las reglas sin ese costo, así que reemplazó a la de 6500 en `config/q_m3.json` (B, 5000 episodios). La decisión de
implemento sigue apagada: prenderla no cambió nada. El fuego varía tanto de una semilla a otra que una diferencia real
menor a ~0.4 ha no se ve ni con 900 pares; para que aprender gane más que eso harían falta otros estados o recompensas,
no más episodios.

## Rocas fijas y recompensas nuevas (30/11/2026)

Pedido del usuario: las rocas no se quitan ni se mueven y están desde el inicio (al azar, de 1 a 12, en cualquier
lugar y de distintos tamaños); y cambiar lo que se premia.

**Rocas.** `eventos.rocas` ahora pone de `min_rocas` a `max_rocas` rocas fijas al crear el campo (ver "Eventos
nuevos"). Ya no salen a media corrida: ni solas, ni al azar, ni las que se soltaban a mano (tecla P y F9 en Unity, el
botón de la página del control remoto). La grúa solo quita restos de avioneta. Se quitó la decisión `rocas` (las tablas
viejas se cargan igual y esa parte se ignora). El juego (`AgenteCoordinador`) prende las rocas fijas y su azar sale cada
890 pasos en vez de 400: antes el 55 % de los eventos eran rocas, así los demás salen igual de seguido. (Después, el
mismo 30/11, el usuario pidió 1/2200 por paso; los resultados de esta sección y de las siguientes son con 1/890.)

**Recompensas nuevas** (`siembra/aprendizaje.py`):

- **Fuego cerca de los tractores** (`R_QUEMADA_CERCA = −1`, `RADIO_QUEMADA_CERCA = 5`): las decisiones `hilera` y
  `paso` de un tractor pagan cada celda que empieza a arder a 5 celdas (50 m) o menos de él. Antes solo contaban sus
  celdas trabajadas; si su decisión dejaba crecer el fuego (por ejemplo, tapándole el paso a la pipa) no le costaba nada.
- **Premio final** (`PREMIO_FINAL = 1`): al entrenar, cada episodio se corre también con las reglas (misma
  configuración y semilla) y el premio es `celdas sembradas de más − 0.1 × tractores × pasos de más`, la misma
  escala del resto de la recompensa (una celda = +1, un paso de tractor = −0.1). Lo recibe cada decisión de la partida,
  repartido para no contarlo dos veces: la que se cierra sin futuro lo recibe entero y la que sigue con otra decisión,
  solo `(1 − descuento)`; el resto le llega por el valor de la siguiente, que también lo trae. Así cada Q aprende el
  promedio del premio final cuando se toma esa acción en ese estado, además de sus pasos. Comparar contra las reglas
  en la misma corrida quita casi todo el ruido del fuego (lo que se quema por mala suerte se quema en las dos). En el
  juego no hay contra qué comparar, así que ahí el premio es 0 y lo que se aprende jugando no cambia nada de eso.
  Entrenar cuesta el doble (cada episodio corre dos veces).

**Resultado.** Se entrenó una tabla v2 nueva con todo esto (6000 episodios, 12 núcleos, ~2.2 h; copias cada ~1000) y se
evaluó con un criterio fijado antes de ver nada (`resultados/rocas_recompensas_30nov/plan_fijado_antes.md`): escoger
entre las copias de 3000 a 6000 episodios en semillas 40000+ y confirmar en 50000+ (360 pares cada vez) que le gane en
puntaje a la tabla del juego (B) con el intervalo completo arriba de 0, sin quemar más ni cubrir menos y sin violaciones.

| Puntaje contra B (IC 95 %) | Semillas | Resultado |
|---|---|---|
| copia de 4032 (la mejor de 3072, 4032, 5088 y 6000) | 40000+ (escoger) | +157.8 ± 130.1 |
| la misma | 50000+ (confirmar) | **+4.1 ± 114.6**: no pasa |
| la misma (ya fuera del criterio) | 70000+ | −38.7 ± 112.5 |

**No se adoptó**: el juego sigue con B. Lo de las semillas 40000+ era sobre todo suerte de escoger la mejor de cuatro
copias ruidosas; para eso está confirmar en otras semillas. La tabla sí se aparta de la regla (~1.2 % de sus
decisiones), sin violaciones de seguridad.

*Ojo, error corregido:* la primera vez que se corrió esta evaluación las tablas se pasaron con rutas relativas; el
modelo las busca desde la carpeta del proyecto, no las encontró y jugó con una tabla vacía —es decir, con las
reglas— sin avisar, así que todo salió "idéntico a las reglas". Desde entonces `evaluar` falla si la tabla no existe
(`_ruta_tabla`, con prueba) y esos resultados se tiraron.

## Despliegues pareados (30/11/2026, madrugada)

Aprender del resultado de partidas enteras es muy ruidoso: el fuego, las avionetas y las fallas cambian el puntaje de
una partida a otra mucho más que cualquier decisión, y con eso ni 6000 episodios bastan para saber si apartarse de la
regla ayuda (ver "Aprendizaje v2" y "Rocas fijas y recompensas nuevas"). `siembra/despliegues.py` mide el efecto de
una decisión directamente:

1. Juega una partida de entrenamiento con las reglas (las mismas partidas al azar de `entrenar`).
2. Escoge hasta 4 de sus decisiones, cada una de un estado distinto y con más de una acción permitida.
3. Vuelve a jugar la partida hasta justo antes de esa decisión y la **copia completa** (`copy.deepcopy`: posiciones,
   fuego, mensajes en camino y el estado de los generadores aleatorios). En cada copia fuerza otra acción y sigue con
   las reglas hasta el final.
4. La diferencia de puntaje (celdas sembradas − 0.1 × tractores × pasos) entre cada copia y la partida original es la
   ventaja de esa acción sobre la regla en ese momento. Como las copias arrancan idénticas (misma suerte), el resto de
   la partida casi no mete ruido. Se revisó que forzar la misma acción repite la partida exacta.

La tabla (`tabla_de_muestras`) es una `TablaQ` con `meta.metodo = "despliegues"`: por estado y acción, el promedio y
la varianza de esas diferencias (la regla vale 0). Decide igual que v2: la regla, salvo que otra acción sea mejor con
confianza (`z` errores estándar, al menos `n_min` comparaciones de cada una). En el juego no sigue aprendiendo
(`aprender` juega como `usar`): lo que se aprende jugando son recompensas por paso y mezclarlas le movería los
promedios. Es mejora de política sobre las reglas por Monte Carlo con números aleatorios comunes.

Para poder copiar el modelo hubo que evitar un ciclo de agentpy (`Object.__getattr__` pide atributos para armar su
mensaje de error y en un objeto a medio copiar eso no termina); `_copiable()` lo cambia por uno que solo dice el nombre
del atributo, y solo en los procesos que copian partidas.

**Resultado** (`resultados/despliegues_30nov/`, criterio fijado antes en `plan_fijado_antes.md`). 2000 partidas de
entrenamiento (12 núcleos, ~1.6 h) dieron 6 598 comparaciones (hilera 2 108, paso 1 363, pipas 3 127). En promedio
salió a favor rodear o soltar la hilera en vez de esperar junto al fuego, ceder el paso a la pipa y mandar todas las
pipas a un fuego que crece, pero con mucho ruido: aunque las copias arrancan idénticas, en cuanto una acción cambia la
partida el fuego tira otros dados, y cada comparación varía ~700–900 celdas. De ahí se armaron 8 tablas (z ∈ {0.5, 1, 2,
3} × n_min ∈ {10, 30}), que se apartan de la regla en 0 a 37 estados.

| Puntaje contra B (IC 95 %) | Semillas | Resultado |
|---|---|---|
| la mejor de las 8 (z = 2, n_min = 10) | 60000+ (escoger) | +18.9 ± 76.9 |
| la misma | 70000+ (confirmar) | **−41.8 ± 72.9**: no pasa |

Las más atrevidas (z = 0.5) perdieron feo en la partida del juego (80 ha): apartarse de la regla en muchos estados
con pocas comparaciones cada uno junta errores. **No se adoptó.**

## Qué quedó claro el 30/11

Juntando las cuatro tandas de semillas nuevas de esa noche (40000+, 50000+, 60000+ y 70000+; 1 440 pares), la tabla
del juego (B) contra las reglas: puntaje −10.5 ± 43.8, quemado −0.14 ± 0.24 ha, cobertura +0.004 ± 0.008 y tiempo
+0.29 ± 0.33 h: **empate**. Con tres maneras distintas de aprender (v2, v2 con premio final y despliegues pareados) y
con criterios fijados antes, nada le gana a las reglas en estas tres decisiones (hilera, paso, pipas). Si apartarse
de la regla ayuda, es por menos de ~45 celdas por partida (menos del 1 % de un campo de 80 ha), que es lo que
alcanzan a ver 1 440 pares. Para que aprender gane de verdad haría falta darle decisiones con más peso (por ejemplo,
dónde y cuándo cortar un cortafuegos, a qué hilera mandar a cada tractor o cuándo cargar diésel y semilla), no más
episodios ni otra forma de premiar estas tres.

## Arreglos al M3 de la revisión (29/11/2026)

Encontrados con una prueba de estrés (todos los eventos juntos y mensajes perdidos) y en campos de 80 ha:

1. **Pipas automáticas** (`coordinador.n_pipas = null`, `ha_por_pipa = 30`): con una sola pipa, en 80 ha el fuego crecía
   más rápido de lo que ella sola alcanza a apagar y se quemaba casi todo el campo en 3 de 5 semillas. Ahora 80 ha
   tienen 3 pipas (20 ha siguen con 1).
2. **Pedidos de pipa repetidos**: sin tractor libre, cada vez que el fuego crecía se acumulaba otro pedido; al apagarse
   se abrían subastas para un fuego que ya no existía. Ahora hay un solo pedido a la vez y se descartan al apagarse.
3. **Corridas "estancadas" que no lo estaban**: apagar fuego y remolcar ya cuentan como avance.
4. **Candado en la estación**: el tractor con turno no podía llegar porque los que esperaban en la puerta le tapaban
   el paso, y daba vueltas hasta quedarse sin diésel. Ahora pierde su turno quien ya debía haber llegado y sigue lejos,
   y un tractor que va y viene entre dos celdas junto a la estación espera unos pasos.
5. **Hilera que empezaba en una roca**: nadie la tomaba (no se oferta por una hilera que empieza en zona prohibida) y la
   corrida se estancaba. La zona ahora dice qué celdas son roca y los tractores empiezan después de ella.
6. **Roca junto a la meta**: a 2 celdas el planificador usaba la distancia Manhattan y "esperar" salía más barato que
   rodear; ahora usa la distancia real. Si la única entrada a su hilera pasa por celdas que le faltan, ya puede pisarlas.
7. **Dos tractores trabados frente a frente** junto a una roca: el que lleva demasiado sin trabajar (sin que sea una
   espera a propósito) suelta la hilera y se hace a un lado.
8. **Métrica de trabajo repetido**: contaba celdas quemadas como "ya hechas"; ahora cuenta las hechas al principio del
   tramo que se vuelve a anunciar (lo que de verdad sería repetir trabajo).
9. Otros: el coordinador vuelve a despertar a un tractor "terminado" si hay hileras abiertas de su labor (el aviso se
   pudo perder), una falla del usuario no se aplica a un tractor junto a la estación, la interfaz web del modelo
   sustituto lee el cuerpo antes de contestar un error (en Windows se cortaba la conexión) y en la vista 2D ya no se
   enciman las etiquetas.

M0, M1 y M2 no cambiaron: la salida para Unity de 36 corridas (M0–M2, 1 a 4 tractores, 3 semillas) es idéntica byte por
byte a la de antes.
