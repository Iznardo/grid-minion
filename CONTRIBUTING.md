# Contribuir a grid-minion

Gracias por querer ayudar. Esta guía explica cómo preparar el entorno, qué
comprobar antes de abrir un pull request y las pocas reglas que mantienen los
datos correctos para quienes ya usan la librería.

## Antes de empezar

- **Errores e ideas:** abre primero un issue con la serie (id de GRID) y la
  partida donde lo viste, qué esperabas y qué devolvió. Para algo más grande
  que un arreglo pequeño, acordad el enfoque en el issue antes de escribir
  código.
- **Acceso a GRID:** los clientes y algunas herramientas necesitan una clave de
  la API de GRID con acceso a los datos que uses. **Los tests no**: no tocan la
  red y funcionan sin clave.
- **Lo que no se comparte:** nunca subas `.env`, claves, descargas crudas de
  GRID ni datos de jugadores sin anonimizar. No pegues claves ni payloads
  crudos en los issues.

## Entorno

```bash
git clone https://github.com/Iznardo/grid-minion
cd grid-minion
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e ".[dev,test]" pytest

# Solo si vas a llamar a GRID (ejemplos, herramientas):
cp .env.example .env             # y rellena GRID_API_KEY
```

La librería soporta Python 3.8 o superior y solo depende de `requests`. No
añadas dependencias de ejecución sin hablarlo antes en un issue.

## Hacer un cambio

1. Crea una rama desde `main` con un nombre corto (`fix/draft-remake`,
   `feat/vision-observer`).
2. Un cambio por pull request. Las refactorizaciones van aparte de los cambios
   de comportamiento.
3. Añade o actualiza los tests junto con el cambio, en `tests/`. Si necesitas
   datos, usa las muestras de `tests/samples/` o recorta otras igual que ellas.
4. Actualiza el README cuando cambies una función pública, un observer o la
   forma de lo que devuelven.

### Lo que no puede cambiar sin querer

- **La salida que consume gridExtractor.**
  `tests/test_contract_gridextractor.py` compara toda la salida de los
  observers con `tests/golden/gridextractor_contract.json`. Si falla, tu
  cambio altera datos que gridExtractor guarda en su base de datos. Solo se
  regenera cuando el cambio es deliberado y está revisado su efecto, e
  indicándolo en el pull request:

  ```bash
  GRID_MINION_UPDATE_GOLDEN=1 python -m pytest tests/test_contract_gridextractor.py
  ```

- **El First Pick en redrafts.** En ERL el primer draft (antes de la
  invalidación) es el que fija el First Pick; `DraftObserver` lo rescata a
  propósito. Cualquier cambio en drafts o remakes necesita un test con un caso
  real (el fixture de `tests/samples/real/` incluye uno).
- **La API pública.** Renombrar o quitar un método, un parámetro o una clave
  del resultado rompe a quien la usa. Mejor añadir algo nuevo y marcar lo viejo
  como obsoleto en el README.

### Fixtures y datos generados

Estos archivos no se editan a mano; se regeneran con su herramienta:

| Archivo | Se regenera con |
|---|---|
| `tests/samples/real/` | `python tests/tools/build_real_fixture.py [series_id] [game_number]` (necesita `GRID_API_KEY`; recorta y anonimiza) |
| `src/grid_minion/data/rift_cells.json` | `python tools/build_rift_cells.py <capturas> [salida.json]` |

## Comprobaciones antes del pull request

El CI ejecuta los tests en Python 3.11, 3.12 y 3.13 en cada pull request;
pásalos antes en local:

```bash
pytest -q
```

## Pull requests

- Explica qué cambia y por qué, y cómo lo comprobaste (tests, la serie con la
  que lo probaste).
- Mensajes de commit con prefijo y en imperativo, como en el historial:
  `feat: …`, `fix: …`, `ci: …`, `docs: …`, `test: …`.
- Todo pull request lo revisa un mantenedor; espera preguntas sobre cualquier
  cambio en lo que devuelven los observers.

## Publicar una versión (mantenedores)

1. Sube `version` en `pyproject.toml` en un commit en `main`.
2. Crea una release en GitHub con el tag `vX.Y.Z`, igual que esa versión.
3. El workflow `publish.yml` comprueba que tag y versión coinciden, pasa los
   tests, construye el paquete y lo publica en PyPI (Trusted Publishing, sin
   token).

## Licencia

Al contribuir aceptas que tus contribuciones se publiquen bajo la
[licencia MIT](LICENSE) del proyecto.
