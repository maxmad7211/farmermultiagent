# Plan de la noche del 30/11/2026 (escrito a las ~03:15, ANTES de ver cualquier evaluación de v3)

Puntaje = celdas sembradas − 0.1 × tractores × pasos (cobertura y tiempo; lo mismo que premia el premio final).

## 1. Tabla v3 (premio final + fuego cerca), como ya estaba fijado
- Paso 1, semillas 40000+ (360 pares): de las copias de 3000 a 6000 episodios, la de mayor puntaje contra la actual (B).
- Paso 2, semillas 50000+ (360 pares): se adopta solo si contra la actual (a) puntaje mayor con el IC 95 % completo
  arriba de 0, (b) no quema más (media <= 0 o el IC incluye 0) y no cubre menos (igual), (c) 0 violaciones.

## 2. Método nuevo: despliegues pareados (independiente de lo que salga en 1)
Idea: en una decisión, se copia la partida completa (mismo estado y misma suerte) y se juega cada acción permitida
hasta el final con las reglas para lo demás; la diferencia de puntaje es la ventaja de esa acción sobre la regla en
ese momento, sin el ruido del resto de la partida. La tabla guarda el promedio y la varianza de esas diferencias por
estado y solo se aparta de la regla con confianza (la misma `TablaQ` v2, omega = 1: promedio exacto).

- Datos: episodios de `_episodio_aleatorio` (semilla de entrenamiento 77), 4 decisiones por episodio, escogidas entre
  los estados distintos de esa partida con más de una acción permitida.
- Candidatas (fijadas ahora): z ∈ {0.5, 1, 2, 3} × n_min ∈ {10, 30} = 8 tablas, todas del mismo conjunto de datos.
- Escoger, semillas 60000+ (360 pares por tabla): la de mayor puntaje medio contra la tabla que esté en el juego en ese
  momento (B, o la v3 si pasó el paso 2).
- Confirmar, semillas 70000+ (360 pares): se adopta solo con el mismo criterio (a), (b) y (c) contra la del juego.
- Si no pasa, el juego se queda con lo que tenga y se documenta igual.
