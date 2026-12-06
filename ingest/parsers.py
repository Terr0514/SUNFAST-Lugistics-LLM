"""Parseo de archivos CSV y JSON subidos por el usuario.

Sin dependencias externas: solo la librería estándar. El objetivo es no
mangar los datos — cada valor se convierte a número o booleano *solo* si la
conversión es reversible; si no, queda como texto.
"""

from __future__ import annotations

import csv
import io
import json
import math
from dataclasses import dataclass, field
from typing import Any

# Topes defensivos: un archivo mal formado no debe agotar la memoria.
MAX_ROWS = 100_000
MAX_COLUMNS = 1_000
csv.field_size_limit(1_000_000)  # 1 MB por campo

_BOOL_TRUE = {"true", "yes", "si", "sí", "verdadero"}
_BOOL_FALSE = {"false", "no", "falso"}

# Claves habituales de envoltorio en APIs JSON: {"data": [...], "total": n}
_ENVELOPE_KEYS = ("data", "results", "items", "records", "rows")


class ParseError(Exception):
    """El archivo entero es inválido; no se puede cargar nada."""


@dataclass
class ParseResult:
    columns: list[str]
    rows: list[dict[str, Any]]
    warnings: list[str] = field(default_factory=list)


def _decode(raw: bytes) -> str:
    """Decodifica intentando UTF-8 (con BOM) y cayendo a Latin-1."""
    for encoding in ("utf-8-sig", "utf-8", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ParseError("No se pudo decodificar el archivo: codificación desconocida.")


def _try_int(text: str) -> int | None:
    """Convierte a int solo si el valor sobrevive la ida y vuelta.

    Así '007', '+5' o '1_000' se quedan como texto en lugar de perder
    información (ceros a la izquierda, signo, separador).
    """
    try:
        number = int(text)
    except ValueError:
        return None
    return number if str(number) == text else None


def _try_float(text: str) -> float | None:
    """Convierte a float si es finito y no altera los dígitos."""
    try:
        number = float(text)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return number if repr(number) == text else None


def coerce_scalar(value: Any) -> Any:
    """Normaliza un valor de celda. Vacío -> None; números y booleanos tipados."""
    if not isinstance(value, str):
        return value
    text = value.strip()
    if text == "":
        return None
    lowered = text.lower()
    if lowered in _BOOL_TRUE:
        return True
    if lowered in _BOOL_FALSE:
        return False
    as_int = _try_int(text)
    if as_int is not None:
        return as_int
    as_float = _try_float(text)
    if as_float is not None:
        return as_float
    return text


def _sniff_delimiter(sample: str) -> str:
    """Detecta el separador; por defecto coma."""
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def parse_csv(raw: bytes) -> ParseResult:
    """Lee un CSV con fila de encabezados y devuelve filas como diccionarios."""
    text = _decode(raw)
    if not text.strip():
        raise ParseError("El archivo está vacío.")

    delimiter = _sniff_delimiter(text[:8192])
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)

    try:
        header = next(reader)
    except StopIteration:
        raise ParseError("El CSV no tiene fila de encabezados.") from None

    if len(header) > MAX_COLUMNS:
        raise ParseError(f"El CSV tiene más de {MAX_COLUMNS} columnas.")

    warnings: list[str] = []
    columns = _dedupe_headers(header, warnings)
    if not columns:
        raise ParseError("El CSV no tiene columnas con nombre.")

    rows: list[dict[str, Any]] = []
    empty_rows = 0

    for line_number, values in enumerate(reader, start=2):
        if not any(value.strip() for value in values):
            empty_rows += 1
            continue
        if len(rows) >= MAX_ROWS:
            warnings.append(
                f"Se alcanzó el tope de {MAX_ROWS:,} filas; el resto no se cargó."
            )
            break

        if len(values) > len(columns):
            warnings.append(
                f"Fila {line_number}: {len(values) - len(columns)} celda(s) "
                "de más, ignoradas."
            )
        elif 0 < len(values) < len(columns):
            warnings.append(
                f"Fila {line_number}: faltan celdas; se rellenan como vacías."
            )

        row = {
            column: coerce_scalar(values[index] if index < len(values) else "")
            for index, column in enumerate(columns)
        }
        rows.append(row)

    if empty_rows:
        warnings.append(f"{empty_rows} fila(s) vacía(s) ignorada(s).")
    if not rows:
        raise ParseError("El CSV solo tiene encabezados, ninguna fila de datos.")

    return ParseResult(columns=columns, rows=rows, warnings=warnings)


def _dedupe_headers(header: list[str], warnings: list[str]) -> list[str]:
    """Normaliza los encabezados: recorta espacios y resuelve duplicados.

    Dos columnas llamadas igual se convertirían en una sola clave de
    diccionario y se perdería una en silencio, así que la renombramos.
    """
    columns: list[str] = []
    seen: set[str] = set()

    for position, raw_name in enumerate(header, start=1):
        name = str(raw_name).strip()
        if not name:
            name = f"columna_{position}"
            warnings.append(
                f"Encabezado vacío en la posición {position}; se llamó '{name}'."
            )

        if name in seen:
            # El sufijo también puede estar ocupado (["a", "a", "a_2"]),
            # así que avanzamos hasta encontrar uno libre.
            suffix = 2
            while f"{name}_{suffix}" in seen:
                suffix += 1
            renamed = f"{name}_{suffix}"
            warnings.append(
                f"Encabezado duplicado '{name}'; el segundo se llamó '{renamed}'."
            )
            name = renamed

        seen.add(name)
        columns.append(name)

    return columns


def _extract_rows(payload: Any) -> list[Any]:
    """Encuentra la lista de registros dentro del JSON, sea cual sea su forma."""
    if isinstance(payload, list):
        return payload

    if isinstance(payload, dict):
        for key in _ENVELOPE_KEYS:
            candidate = payload.get(key)
            if (
                isinstance(candidate, list)
                and candidate
                and all(isinstance(item, dict) for item in candidate)
            ):
                return candidate
        if len(payload) == 1:
            (_, candidate), = payload.items()
            if (
                isinstance(candidate, list)
                and candidate
                and all(isinstance(item, dict) for item in candidate)
            ):
                return candidate
        # Un objeto suelto se trata como una única fila.
        return [payload]

    raise ParseError(
        "El JSON debe ser una lista de objetos o un objeto. "
        f"Se encontró: {type(payload).__name__}."
    )


def parse_json(raw: bytes) -> ParseResult:
    """Lee un JSON (lista de objetos, objeto suelto o sobre con lista)."""
    text = _decode(raw)
    if not text.strip():
        raise ParseError("El archivo está vacío.")

    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ParseError(
            f"JSON inválido en la línea {exc.lineno}, columna {exc.colno}: {exc.msg}"
        ) from exc

    raw_rows = _extract_rows(payload)
    if not raw_rows:
        raise ParseError("El JSON no contiene registros.")

    warnings: list[str] = []
    columns: list[str] = []
    seen: set[str] = set()
    rows: list[dict[str, Any]] = []

    for item in raw_rows:
        if len(rows) >= MAX_ROWS:
            warnings.append(
                f"Se alcanzó el tope de {MAX_ROWS:,} registros; el resto no se cargó."
            )
            break

        if not isinstance(item, dict):
            # Una lista de escalares ([1, 2, 3]) se guarda bajo "value".
            item = {"value": item}
            if "value" not in seen:
                seen.add("value")
                columns.append("value")

        row: dict[str, Any] = {}
        for key, value in item.items():
            name = str(key).strip()
            if name not in seen:
                if len(columns) >= MAX_COLUMNS:
                    warnings.append(
                        f"Se superaron {MAX_COLUMNS} columnas; "
                        f"la clave '{name}' se ignoró."
                    )
                    continue
                seen.add(name)
                columns.append(name)
            row[name] = coerce_scalar(value) if isinstance(value, str) else value

        rows.append(row)

    if not rows:
        raise ParseError("El JSON no contiene registros.")

    # Segunda pasada: hasta aquí no se conocían todas las columnas, así que
    # una fila temprana no puede rellenar las claves que aparecen después.
    # Todas las filas comparten las mismas claves, que es lo que espera la vista.
    for row in rows:
        for column in columns:
            row.setdefault(column, None)

    return ParseResult(columns=columns, rows=rows, warnings=warnings)


def detect_file_type(filename: str, raw: bytes) -> str:
    """Decide si el archivo es CSV o JSON. La extensión manda; el contenido decide."""
    lowered = filename.lower()
    if lowered.endswith(".csv"):
        return "csv"
    if lowered.endswith(".json"):
        return "json"

    # Sin extensión útil: miramos el primer carácter significativo.
    sample = _decode(raw[:4096]).lstrip()
    return "json" if sample.startswith(("{", "[")) else "csv"


def parse(raw: bytes, file_type: str) -> ParseResult:
    """Punto de entrada: despacha al parser correspondiente."""
    if file_type == "csv":
        return parse_csv(raw)
    if file_type == "json":
        return parse_json(raw)
    raise ParseError(f"Tipo de archivo no soportado: {file_type}")
