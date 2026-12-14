import gzip
import os
import threading
import requests
import time
import json
import re
import logging
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO
from typing import Collection, Dict, Any, Iterator, Optional, List, Union
from .exceptions import (
    GridAPIError, 
    GridAuthError, 
    GridRateLimitError, 
    GridNetworkError, 
    GridDataError
)
from ._http import parse_retry_after
from .io import parse_jsonl_lines

logger = logging.getLogger(__name__)


class GridDownloadBudget:
    """One local download quota per API key, shareable across REST clients.

    Serialize admission through the response headers. A streamed body can
    still be consumed while another client starts its next request.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._resume_at = None

    def request(self, session, method, url, default_wait, **kwargs):
        with self._lock:
            if self._resume_at is not None:
                delay = max(0.0, self._resume_at - time.monotonic())
                logger.info("GRID download budget exhausted, waiting %.2fs", delay)
                time.sleep(delay)
                self._resume_at = None
            response = session.request(method, url, **kwargs)
            # GRID often sends quota headers on the redirect, while the
            # storage service returning the final 200 sends none.
            for hop in (*getattr(response, "history", ()), response):
                headers = getattr(hop, "headers", {})
                if headers.get("x-ratelimit-remaining") == "0":
                    seconds = parse_retry_after(headers.get("x-ratelimit-reset"), default_wait)
                    self._resume_at = max(self._resume_at or 0, time.monotonic() + seconds)
            if response.status_code == 429:
                seconds = parse_retry_after(response.headers.get("Retry-After"), default_wait)
                self._resume_at = max(self._resume_at or 0, time.monotonic() + seconds)
            return response


class GridRestClient:
    """
    Cliente para interactuar con las APIs REST de GRID para la descarga de archivos.
    
    Permite descargar resúmenes de Riot (End State), timelines (LiveStats) y 
    eventos comprimidos de GRID.
    """
    BASE_URL = "https://api.grid.gg"

    def __init__(self, api_key: str, max_retries: int = 5, timeout: tuple = (10, 60),
                 *, budget: Optional[GridDownloadBudget] = None):
        """
        Inicializa el cliente REST.

        Args:
            api_key (str): Tu clave de API de GRID.
            max_retries (int): Número máximo de reintentos para Rate Limits o errores 5xx (default: 5).
            timeout (tuple): Timeout (connect, read) en segundos (default: (10, 60)).
            budget: Cuota opcional compartida entre clientes REST de la misma clave.
        """
        self.budget = budget if budget is not None else GridDownloadBudget()
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = requests.Session()
        self.session.headers.update({
            "x-api-key": api_key,
            # Aceptamos JSON y zip
            "Accept": "application/json, application/zip" 
        })

    def _request(self, method: str, endpoint: str, params: Optional[Dict] = None, stream: bool = False) -> Optional[requests.Response]:
        """
        Método interno que gestiona la construcción de URL, reintentos y errores comunes.
        """
        url = f"{self.BASE_URL}/{endpoint.lstrip('/')}"
        
        for attempt in range(1, self.max_retries + 1):
            try:
                # Backoff exponencial (5s, 7.5s, 11.25s, 16.9s, 25.3s)
                default_wait = 5 * (1.5 ** (attempt - 1))

                response = self.budget.request(
                    self.session, method, url, default_wait,
                    params=params, stream=stream, timeout=self.timeout,
                )

                # --- 1. GESTIÓN RATE LIMIT (429) ---
                if response.status_code == 429:
                    response.close()
                    wait_time = parse_retry_after(
                        response.headers.get("Retry-After"), default_wait)
                    
                    if attempt == self.max_retries:
                        raise GridRateLimitError(f"Rate Limit HTTP 429 persistente tras {self.max_retries} intentos.", status_code=429)

                    logger.warning(f"HTTP 429. Esperando {wait_time:.2f}s... ({attempt}/{self.max_retries})")
                    # The shared budget enforces the delay before every retry.
                    continue

                # --- 2. GESTIÓN DE ARCHIVO NO ENCONTRADO (404) ---
                if response.status_code == 404:
                    logger.warning(f"404 No encontrado: {endpoint}")
                    return None

                # --- 3. GESTIÓN DE ERRORES DE AUTENTICACIÓN (401, 403) ---
                if response.status_code in [401, 403]:
                    raise GridAuthError(f"Error de autenticación {response.status_code}: Verifique su API Key.", status_code=response.status_code)

                # --- 4. GESTIÓN DE OTROS ERRORES DE CLIENTE (4xx) ---
                if 400 <= response.status_code < 500:
                    raise GridAPIError(f"Error HTTP {response.status_code}: petición REST rechazada.", status_code=response.status_code)

                # --- 5. GESTIÓN DE ERRORES DE SERVIDOR (5xx) ---
                if response.status_code >= 500:
                    if attempt == self.max_retries:
                         raise GridAPIError(f"Error de servidor persistente {response.status_code}.", status_code=response.status_code)
                    
                    logger.warning(f"Error Servidor {response.status_code}. Reintentando en {default_wait}s...")
                    time.sleep(default_wait)
                    continue

                return response

            except requests.exceptions.RequestException as e:
                if attempt == self.max_retries:
                    raise GridNetworkError(f"Error de conexión final tras {self.max_retries} intentos: {e}")
                
                logger.warning(f"Error de red ({e}). Reintentando...")
                time.sleep(default_wait)
                continue
        
        return None

    def get_available_files(self, series_id: str) -> List[Dict[str, Any]]:
        """
        Consulta qué archivos están listos para descargar para una serie.

        Args:
            series_id (str): ID de la serie de GRID.

        Returns:
            List[Dict[str, Any]]: Lista de metadatos de archivos disponibles.
        """
        endpoint = f"/file-download/list/{series_id}"
        response = self._request("GET", endpoint)
        if response:
            return response.json().get("files", [])
        return []

    def get_riot_livestats_manifest(self, series_id: str) -> List[Dict[str, Any]]:
        """
        Devuelve los metadatos de todos los archivos Riot LiveStats listados por GRID.

        En ligas como LPL, una serie de 3-5 mapas puede listar muchos archivos
        `events-riot-game-N` que no corresponden 1:1 con el número de partida real.
        Este método no descarga nada: solo expone el manifest oficial para que el
        consumidor pueda decidir si agrupa fragments.
        """
        files = self.get_available_files(series_id)
        manifest: List[Dict[str, Any]] = []
        for file_info in files:
            file_id = str(file_info.get("id", ""))
            match = re.match(r"events-riot-game-(\d+)$", file_id)
            if not match:
                continue
            item = dict(file_info)
            item["game_number"] = int(match.group(1))
            manifest.append(item)
        return sorted(manifest, key=lambda item: item["game_number"])

    def get_riot_livestats_fragments(
        self,
        series_id: str,
        game_numbers: Optional[List[int]] = None,
        parse_json: bool = True
    ) -> List[Dict[str, Any]]:
        """
        Descarga fragments Riot LiveStats usando exclusivamente el manifest de GRID.

        No hace probing incremental de `game_number`: solo descarga archivos que
        `get_available_files()` declara como listos. La salida conserva la metadata
        para que capas superiores puedan agrupar con diagnóstico.
        """
        wanted = set(game_numbers) if game_numbers is not None else None
        fragments: List[Dict[str, Any]] = []
        for item in self.get_riot_livestats_manifest(series_id):
            game_number = item["game_number"]
            if wanted is not None and game_number not in wanted:
                continue
            fragments.append({
                "game_number": game_number,
                "file": item,
                "events": self.get_riot_livestats(series_id, game_number, parse_json=parse_json)
            })
        return fragments

    def get_riot_summary(self, series_id: str, game_number: int = 1) -> Optional[Dict[str, Any]]:
        """
        Descarga el resumen del juego (End State) proporcionado por Riot.

        Args:
            series_id (str): ID de la serie de GRID.
            game_number (int): Número de partida dentro de la serie (default: 1).

        Returns:
            Optional[Dict[str, Any]]: Diccionario con los datos finales de la partida.
        """
        endpoint = f"/file-download/end-state/riot/series/{series_id}/games/{game_number}/summary"
        response = self._request("GET", endpoint)
        
        if response:
            try:
                return response.json()
            except json.JSONDecodeError as e:
                raise GridDataError(f"Error parseando JSON de Riot Summary: {e}")
        return None

    def get_tencent_details(
        self,
        series_id: str,
        game_number: int = 1,
        parse_json: bool = True
    ) -> Union[Dict[str, Any], str, None]:
        """
        Descarga el end-state de Tencent para partidas LPL.

        GRID no lo documenta junto al Riot Summary, pero aparece en el manifest
        (`get_available_files`) como `state-tencent-game-N`.
        """
        endpoint = f"/file-download/end-state/tencent/series/{series_id}/games/{game_number}"
        response = self._request("GET", endpoint)

        if not response:
            return None

        if not parse_json:
            return response.text

        try:
            return response.json()
        except json.JSONDecodeError as e:
            raise GridDataError(f"Error parseando JSON de Tencent Details: {e}")

    def get_riot_livestats(self, series_id: str, game_number: int = 1, parse_json: bool = True) -> Union[List[Dict], str, None]:
        """
        Descarga los LiveStats de Riot (Timeline en formato JSON Lines).

        Args:
            series_id (str): ID de la serie de GRID.
            game_number (int): Número de partida (default: 1).
            parse_json (bool): Si es True, parsea el JSONL a una lista de diccionarios.

        Returns:
            Union[List[Dict], str, None]: Lista de eventos, string crudo o None.
        """
        if parse_json:
            stream = self.iter_riot_livestats(series_id, game_number)
            return None if stream is None else list(stream)
        endpoint = f"/file-download/events/riot/series/{series_id}/games/{game_number}"
        response = self._request("GET", endpoint)
        return response.text if response else None

    def iter_riot_livestats(
        self,
        series_id: str,
        game_number: int = 1,
        schemas: Optional[Collection[str]] = None,
    ) -> Optional[Iterator[Dict[str, Any]]]:
        """
        Recorre los LiveStats de Riot en streaming, evento a evento.

        Alternativa a `get_riot_livestats()` que no carga el fichero entero
        (~100 MB por partida, ~500 MB como lista en memoria): solo vive en
        memoria el evento en curso. El resultado se puede pasar tal cual a
        `GameEventProcessor.process_bundle(riot_livestats=...)`.

        Args:
            series_id (str): ID de la serie de GRID.
            game_number (int): Número de partida (default: 1).
            schemas: Si se indica, solo se parsean las líneas con esos
                `rfc461Schema` (ver `GameEventProcessor.wanted_schemas()`).

        Returns:
            Un iterador de eventos, o `None` si el archivo no existe (404),
            igual que `get_riot_livestats()`. El iterador solo se puede
            recorrer una vez. Un corte de red a mitad de descarga lanza
            `GridNetworkError` (no se reintenta a medias: vuelve a llamar).
        """
        endpoint = f"/file-download/events/riot/series/{series_id}/games/{game_number}"
        response = self._request("GET", endpoint, stream=True)
        if not response:
            return None
        return self._stream_jsonl(response, schemas, f"Riot LiveStats {series_id}/{game_number}")

    @staticmethod
    def _stream_jsonl(response, schemas, source) -> Iterator[Dict[str, Any]]:
        try:
            yield from parse_jsonl_lines(
                response.iter_lines(chunk_size=1 << 16), schemas=schemas, source=source)
        except requests.exceptions.RequestException as e:
            raise GridNetworkError(f"Descarga de {source} interrumpida: {e}")
        finally:
            response.close()

    def download_riot_livestats(
        self,
        series_id: str,
        game_number: int,
        path: Union[str, Path],
    ) -> Optional[Path]:
        """
        Guarda en disco el fichero crudo de LiveStats de Riot (JSON Lines).

        Para archivar una partida o reprocesarla sin volver a descargarla
        (`grid_minion.io.iter_jsonl(path)`). Si `path` termina en `.gz` se
        guarda comprimido. La escritura es atómica: un fallo a medias no deja
        un fichero truncado en `path`.

        Returns:
            La ruta escrita, o `None` si el archivo no existe (404).
        """
        endpoint = f"/file-download/events/riot/series/{series_id}/games/{game_number}"
        response = self._request("GET", endpoint, stream=True)
        if not response:
            return None

        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        opener = gzip.open if path.suffix == ".gz" else open
        try:
            with opener(tmp, "wb") as fh:
                for chunk in response.iter_content(chunk_size=1 << 20):
                    if chunk:
                        fh.write(chunk)
            os.replace(tmp, path)
        except requests.exceptions.RequestException as e:
            raise GridNetworkError(
                f"Descarga de Riot LiveStats {series_id}/{game_number} interrumpida: {e}")
        finally:
            response.close()
            if tmp.exists():
                tmp.unlink()
        return path

    def get_grid_events(self, series_id: str) -> Optional[List[Dict[str, Any]]]:
        """
        Descarga y descomprime los eventos de GRID (ZIP conteniendo archivos JSONL).

        Args:
            series_id (str): ID de la serie de GRID.

        Returns:
            Optional[List[Dict[str, Any]]]: Lista combinada de todos los eventos encontrados.
        """
        endpoint = f"/file-download/events/grid/series/{series_id}"
        response = self._request("GET", endpoint)

        if not response:
            return None

        try:
            combined_events = []
            with ZipFile(BytesIO(response.content)) as zip_file:
                filelist = zip_file.namelist()
                if not filelist:
                    logger.warning(f"ZIP vacío para series {series_id}")
                    return None

                for filename in filelist:
                    if filename.endswith(".jsonl"):
                        with zip_file.open(filename) as infile:
                            combined_events.extend(parse_jsonl_lines(infile, source=filename))
            return combined_events
        except Exception as e:
            raise GridDataError(f"Error procesando ZIP de GRID para {series_id}: {e}")

    def get_grid_endstate(self, series_id: str) -> Optional[Dict[str, Any]]:
        """
        Descarga el estado final de la serie de GRID (Rosters y PUUIDs).

        Args:
            series_id (str): ID de la serie de GRID.

        Returns:
            Optional[Dict[str, Any]]: Diccionario con el EndState de GRID.
        """
        endpoint = f"/file-download/end-state/grid/series/{series_id}"
        response = self._request("GET", endpoint)
        
        if response:
            try:
                return response.json()
            except json.JSONDecodeError as e:
                raise GridDataError(f"Error parseando JSON del EndState de GRID para {series_id}: {e}")
        return None
