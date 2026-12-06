"""Carga de archivos a la base de datos.

Todo el trabajo ocurre dentro de una transacción: o se guardan el dataset y
todas sus filas, o no se guarda nada. Un archivo a medias sería peor que un
error limpio.
"""

from __future__ import annotations

from dataclasses import dataclass

from django.db import transaction

from .models import Dataset, Record
from .parsers import ParseError, ParseResult, detect_file_type, parse

# Tamaño de lote para bulk_create: equilibra memoria y número de queries.
BATCH_SIZE = 1_000

# Cuántas filas se muestran en la vista previa del detalle.
PREVIEW_LIMIT = 20


@dataclass
class IngestResult:
    dataset: Dataset
    warnings: list[str]


def load_file(uploaded_file, name: str = "") -> IngestResult:
    """Procesa un archivo subido y lo guarda.

    Lanza ParseError si el archivo es inválido. El Dataset solo se crea si el
    parseo tuvo éxito, así la tabla no acumula registros de cargas fallidas.

    `name` es el nombre visible del dataset; si va vacío se usa el del archivo.
    """
    filename = uploaded_file.name or "archivo"
    raw = uploaded_file.read()

    if not raw:
        raise ParseError("El archivo está vacío.")

    file_type = detect_file_type(filename, raw)
    result: ParseResult = parse(raw, file_type)

    # Leer el archivo movió el cursor al final. Sin rebobinar, el FileField
    # guardaría un archivo de 0 bytes.
    uploaded_file.seek(0)

    with transaction.atomic():
        dataset = Dataset.objects.create(
            name=name or filename,
            source_file=uploaded_file,
            file_type=file_type,
            status=Dataset.Status.READY,
            row_count=len(result.rows),
            columns=result.columns,
        )

        # Se crean de golpe para no hacer una query por fila. En SQLite el
        # JSONField se serializa aquí, un solo INSERT por lote.
        records = [
            Record(dataset=dataset, row_number=index, data=row)
            for index, row in enumerate(result.rows, start=1)
        ]
        Record.objects.bulk_create(records, batch_size=BATCH_SIZE)

    return IngestResult(dataset=dataset, warnings=result.warnings)


def preview_rows(dataset: Dataset, limit: int = 20):
    """Devuelve las primeras filas de un dataset, para mostrarlas."""
    return dataset.records.all()[:limit]
