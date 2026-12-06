"""Importación con vista previa: compara el archivo contra la base y describe
los cambios antes de aplicarlos.

El flujo es en dos fases y a propósito:

    analizar(archivo)  ->  Cambio[]        (no toca la base)
    aplicar(cambios)   ->  Resultado       (escribe, en una transacción)

Así el usuario ve "3 actualizan, 1 crea, 1 borra" y decide. Un archivo
incompleto o filtrado no destruye nada por accidente: nada se escribe hasta
que la persona confirma.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from django.db import transaction

from .exportacion import ACCION_BORRAR, COLUMNA_ACCION, CAMPOS_DOCUMENTO
from .models import (
    CostoProveedor,
    Documento,
    Empresa,
    Equipo,
    EstadoViaje,
    Proveedor,
    Viaje,
)

# Las fechas de Excel vienen en estos formatos cuando el usuario no usa ISO.
FORMATOS_FECHA = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d")

ESTADOS_ENTRADA = {
    "por confirmar": EstadoViaje.POR_CONFIRMAR,
    "por_confirmar": EstadoViaje.POR_CONFIRMAR,
    "en tránsito": EstadoViaje.EN_TRANSITO,
    "en transito": EstadoViaje.EN_TRANSITO,
    "en_transito": EstadoViaje.EN_TRANSITO,
    "entregado": EstadoViaje.ENTREGADO,
    "facturado": EstadoViaje.FACTURADO,
    "cancelado": EstadoViaje.POR_CONFIRMAR,
}


class ErrorImportacion(Exception):
    """El archivo entero es inutilizable."""


# ------------------------------------------------------------------ resultados


@dataclass
class Cambio:
    """Una diferencia entre el archivo y la base, todavía sin aplicar."""

    folio: str
    tipo: str  # crear | actualizar | borrar | sin_cambios | error
    campos: dict[str, tuple] = field(default_factory=dict)  # campo: (antes, después)
    documentos: list[str] = field(default_factory=list)
    mensaje: str = ""

    @property
    def hay_cambios(self) -> bool:
        return bool(self.campos) or bool(self.documentos)


@dataclass
class Analisis:
    cambios: list[Cambio] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)

    def por_tipo(self, tipo: str) -> list[Cambio]:
        return [c for c in self.cambios if c.tipo == tipo]

    @property
    def resumen(self) -> dict[str, int]:
        conteo: dict[str, int] = {}
        for c in self.cambios:
            conteo[c.tipo] = conteo.get(c.tipo, 0) + 1
        return conteo

    @property
    def aplicable(self) -> bool:
        """Hay algo que hacer y ningún error bloqueante."""
        if self.por_tipo("error"):
            return False
        return any(c.tipo in ("crear", "actualizar", "borrar") for c in self.cambios)


# -------------------------------------------------------------------- parsing


def _a_fecha(valor, campo: str, folio: str) -> date | None:
    """Acepta ISO y los formatos que Excel suele producir."""
    texto = str(valor or "").strip()
    if not texto:
        return None
    for formato in FORMATOS_FECHA:
        try:
            return datetime.strptime(texto, formato).date()
        except ValueError:
            continue
    raise ValueError(
        f"Fecha inválida en {campo} del viaje {folio}: '{texto}'. "
        f"Se espera AAAA-MM-DD."
    )


def _a_decimal(valor, campo: str, folio: str) -> Decimal | None:
    """Convierte a decimal, ignorando separadores de miles y símbolo de peso."""
    texto = str(valor or "").strip().replace("$", "").replace(",", "")
    if not texto:
        return None
    try:
        return Decimal(texto)
    except InvalidOperation:
        raise ValueError(
            f"Número inválido en {campo} del viaje {folio}: '{valor}'."
        ) from None


def _a_estado(valor, folio: str, avisos: list[str]) -> str:
    clave = str(valor or "").strip().lower()
    estado = ESTADOS_ENTRADA.get(clave)
    if estado is None:
        avisos.append(
            f"Viaje {folio}: estado desconocido '{valor}'; se usa 'por_confirmar'."
        )
        return EstadoViaje.POR_CONFIRMAR
    return estado


def _limpiar_folio(valor) -> str:
    """El folio siempre es texto.

    Excel convierte ``20418`` en número, y a veces en ``20418.0`` al
    reexportar. Se normaliza para que el ida y vuelta no cree duplicados.
    """
    texto = str(valor or "").strip()
    if texto.endswith(".0"):
        texto = texto[:-2]
    return texto


# ------------------------------------------------------------------ lectura


def _leer_json(contenido: str) -> tuple[list[dict], list[dict]]:
    """Devuelve (viajes, documentos_sueltos). Los documentos del JSON van
    anidados dentro de cada viaje."""
    try:
        datos = json.loads(contenido)
    except json.JSONDecodeError as exc:
        raise ErrorImportacion(
            f"JSON inválido en la línea {exc.lineno}: {exc.msg}"
        ) from exc

    if isinstance(datos, list):
        viajes = datos
    elif isinstance(datos, dict) and "viajes" in datos:
        viajes = datos["viajes"]
    else:
        raise ErrorImportacion(
            "El JSON debe ser una lista de viajes o un objeto con la clave 'viajes'."
        )

    if not isinstance(viajes, list):
        raise ErrorImportacion("La clave 'viajes' debe contener una lista.")
    return viajes, []


def _leer_csv(contenido: str) -> tuple[list[dict], list[dict]]:
    """Lee el CSV de viajes. Si trae la columna 'nombre', es de documentos."""
    lector = csv.DictReader(io.StringIO(contenido))
    if not lector.fieldnames:
        raise ErrorImportacion("El CSV no tiene encabezados.")

    encabezados = {h.strip().lower() for h in lector.fieldnames}

    # Un CSV con folio+nombre+url es el archivo de documentos.
    if {"nombre", "url"} <= encabezados and "precio_cliente" not in encabezados:
        return [], list(lector)

    if "folio" not in encabezados:
        raise ErrorImportacion(
            "Falta la columna 'folio', que es la clave para identificar los viajes."
        )

    return list(lector), []


def leer(contenido: str, nombre: str) -> tuple[list[dict], list[dict]]:
    """Despacha según la extensión; cae al contenido si no la hay."""
    bajo = nombre.lower()
    if bajo.endswith(".json"):
        return _leer_json(contenido)
    if bajo.endswith(".csv"):
        return _leer_csv(contenido)
    return _leer_json(contenido) if contenido.lstrip()[:1] in "[{" else _leer_csv(contenido)


# ------------------------------------------------------------------ análisis


def _cargar_documentos_sueltos(filas: list[dict], analisis: Analisis) -> None:
    """Adjunta un CSV de documentos a la lista de cambios de cada viaje."""
    por_folio: dict[str, list[dict]] = {}
    for fila in filas:
        folio = _limpiar_folio(fila.get("folio"))
        if folio:
            por_folio.setdefault(folio, []).append(fila)

    for cambio in analisis.cambios:
        for fila in por_folio.get(cambio.folio, []):
            nombre = (fila.get("nombre") or "").strip()
            if nombre:
                cambio.documentos.append(nombre)


def analizar(contenido: str, nombre_archivo: str) -> Analisis:
    """Compara el archivo contra la base. No escribe nada."""
    viajes, documentos = leer(contenido, nombre_archivo)
    analisis = Analisis()

    for fila in viajes:
        folio = _limpiar_folio(fila.get("folio"))
        if not folio:
            analisis.avisos.append("Hay una fila sin folio; se omite.")
            continue

        accion = str(fila.get(COLUMNA_ACCION, "") or "").strip().lower()
        existente = Viaje.objects.filter(folio=folio).first()

        if accion == ACCION_BORRAR:
            if existente is None:
                analisis.avisos.append(
                    f"Se pidió borrar el viaje {folio}, pero no existe."
                )
                continue
            analisis.cambios.append(
                Cambio(folio=folio, tipo="borrar", mensaje="Se eliminará el viaje.")
            )
            continue

        try:
            nuevos = _valores_de_fila(fila, folio, analisis.avisos)
        except ValueError as exc:
            analisis.cambios.append(
                Cambio(folio=folio, tipo="error", mensaje=str(exc))
            )
            continue

        if existente is None:
            cambio = Cambio(
                folio=folio,
                tipo="crear",
                campos={k: (None, v) for k, v in nuevos.items()},
            )
            _comparar_documentos_nuevos(fila, cambio)
        else:
            diferencias = _diferencias(existente, nuevos)
            cambio = Cambio(folio=folio, tipo="actualizar" if diferencias else "sin_cambios", campos=diferencias)
            _comparar_documentos(existente, fila, cambio)

        # Un viaje sin cambios en sus campos puede tener documentos nuevos:
        # en ese caso deja de ser "sin cambios".
        if cambio.tipo == "sin_cambios" and cambio.documentos:
            cambio.tipo = "actualizar"

        analisis.cambios.append(cambio)

    if documentos:
        _cargar_documentos_sueltos(documentos, analisis)

    if not analisis.cambios:
        analisis.avisos.append("El archivo no contenía viajes reconocibles.")

    return analisis


def _valores_de_fila(fila: dict, folio: str, avisos: list[str]) -> dict:
    """Extrae de la fila los valores ya tipados, listos para el modelo."""
    empresa_nombre = (fila.get("empresa") or "").strip()
    if not empresa_nombre:
        raise ValueError(f"El viaje {folio} no indica empresa.")

    valores = {
        "empresa_nombre": empresa_nombre,
        "estado": _a_estado(fila.get("estado"), folio, avisos),
        "origen": (fila.get("origen") or "").strip(),
        "destino": (fila.get("destino") or "").strip(),
        "equipo": (fila.get("equipo") or "").strip().lower(),
        "producto": (fila.get("producto") or "").strip(),
        "fecha_carga": _a_fecha(fila.get("fecha_carga"), "fecha_carga", folio),
        "fecha_entrega": _a_fecha(fila.get("fecha_entrega"), "fecha_entrega", folio),
        "unidad": (fila.get("unidad") or "").strip() or None,
        "operador": (fila.get("operador") or "").strip() or None,
        "gps_url": (fila.get("gps_url") or "").strip() or None,
        "factura": (fila.get("factura") or "").strip() or None,
        "precio_cliente": _a_decimal(fila.get("precio_cliente"), "precio_cliente", folio),
        "proveedor_nombre": (fila.get("proveedor") or "").strip() or None,
        "costo_proveedor": _a_decimal(
            fila.get("costo_proveedor"), "costo_proveedor", folio
        ),
    }

    if valores["fecha_carga"] is None:
        raise ValueError(f"El viaje {folio} no tiene fecha_carga.")
    if valores["precio_cliente"] is None:
        raise ValueError(f"El viaje {folio} no tiene precio_cliente.")
    if valores["equipo"] not in {e.value for e in Equipo}:
        raise ValueError(
            f"Equipo inválido en el viaje {folio}: '{valores['equipo']}'. "
            f"Se espera 'seco' o 'refrigerado'."
        )

    # Los dos campos internos van juntos o ninguno (lo exige la restricción).
    if (valores["proveedor_nombre"] is None) != (valores["costo_proveedor"] is None):
        raise ValueError(
            f"El viaje {folio} declara proveedor sin costo (o al revés); "
            "ambos van juntos o ninguno."
        )

    return valores


def _diferencias(viaje: Viaje, nuevos: dict) -> dict[str, tuple]:
    """Qué campos cambian, como {campo: (antes, después)}."""
    actuales = {
        "empresa_nombre": viaje.empresa.nombre,
        "estado": viaje.estado,
        "origen": viaje.origen,
        "destino": viaje.destino,
        "equipo": viaje.equipo,
        "producto": viaje.producto,
        "fecha_carga": viaje.fecha_carga,
        "fecha_entrega": viaje.fecha_entrega,
        "unidad": viaje.unidad,
        "operador": viaje.operador,
        "gps_url": viaje.gps_url,
        "factura": viaje.factura,
        "precio_cliente": viaje.precio_cliente,
        "proveedor_nombre": viaje.proveedor.nombre if viaje.proveedor else None,
        "costo_proveedor": viaje.costo_proveedor,
    }
    return {
        campo: (actuales.get(campo), nuevo)
        for campo, nuevo in nuevos.items()
        if actuales.get(campo) != nuevo
    }


def _comparar_documentos(viaje: Viaje, fila: dict, cambio: Cambio) -> None:
    """Añade al cambio los documentos nuevos que traiga el JSON."""
    docs = fila.get("documentos")
    if not isinstance(docs, list):
        return
    existentes = set(viaje.documentos.values_list("nombre", flat=True))
    for doc in docs:
        if isinstance(doc, dict):
            nombre = (doc.get("nombre") or "").strip()
            if nombre and nombre not in existentes:
                cambio.documentos.append(nombre)


def _comparar_documentos_nuevos(fila: dict, cambio: Cambio) -> None:
    """Para un viaje que se va a crear, todos sus documentos son nuevos."""
    docs = fila.get("documentos")
    if not isinstance(docs, list):
        return
    for doc in docs:
        if isinstance(doc, dict):
            nombre = (doc.get("nombre") or "").strip()
            if nombre:
                cambio.documentos.append(nombre)


# ------------------------------------------------------------------ aplicación


@dataclass
class Resultado:
    creados: int = 0
    actualizados: int = 0
    borrados: int = 0
    documentos_creados: int = 0

    @property
    def total(self) -> int:
        return self.creados + self.actualizados + self.borrados


def aplicar(analisis: Analisis, contenido: str, nombre_archivo: str) -> Resultado:
    """Escribe los cambios en una sola transacción.

    Vuelve a leer el archivo en lugar de confiar en lo analizado: entre el
    análisis y la confirmación pueden haber pasado minutos, y el estado de la
    base pudo cambiar.
    """
    if analisis.por_tipo("error"):
        raise ErrorImportacion("El análisis tiene errores; no se aplicó nada.")

    viajes, _ = leer(contenido, nombre_archivo)
    por_folio: dict[str, dict] = {
        _limpiar_folio(f.get("folio")): f for f in viajes if f.get("folio")
    }

    resultado = Resultado()

    with transaction.atomic():
        for cambio in analisis.cambios:
            fila = por_folio.get(cambio.folio)
            if fila is None and cambio.tipo != "borrar":
                continue

            if cambio.tipo == "borrar":
                Viaje.objects.filter(folio=cambio.folio).delete()
                resultado.borrados += 1
                continue

            avisos: list[str] = []
            valores = _valores_de_fila(fila, cambio.folio, avisos)

            empresa, _ = Empresa.objects.get_or_create(
                nombre=valores.pop("empresa_nombre")
            )
            nombre_prov = valores.pop("proveedor_nombre")
            proveedor = None
            if nombre_prov:
                proveedor, _ = Proveedor.objects.get_or_create(nombre=nombre_prov)

            viaje, nuevo = Viaje.objects.update_or_create(
                folio=cambio.folio,
                defaults={**valores, "empresa": empresa, "proveedor": proveedor},
            )
            resultado.creados += int(nuevo)
            resultado.actualizados += int(not nuevo)

            resultado.documentos_creados += _guardar_documentos(viaje, fila)

    return resultado


def _guardar_documentos(viaje: Viaje, fila: dict) -> int:
    """Crea los documentos que traiga la fila. No borra los ausentes."""
    docs = fila.get("documentos")
    if not isinstance(docs, list):
        return 0

    creados = 0
    for doc in docs:
        if not isinstance(doc, dict):
            continue
        nombre = (doc.get("nombre") or "").strip()
        url = (doc.get("url") or "").strip()
        if not nombre or not url:
            continue
        _, nuevo = Documento.objects.update_or_create(
            viaje=viaje,
            nombre=nombre,
            defaults={"url": url, "interno": bool(doc.get("interno", False))},
        )
        creados += int(nuevo)
    return creados


def analizar_costos(contenido: str, nombre_archivo: str) -> Analisis:
    """Análisis del catálogo de costos (archivo aparte)."""
    viajes, _ = leer(contenido, nombre_archivo)
    analisis = Analisis()

    for fila in viajes:
        clave = " | ".join(
            str(fila.get(c, "")).strip()
            for c in ("origen", "destino", "equipo", "proveedor", "fecha")
        )
        if not all(str(fila.get(c, "")).strip() for c in ("origen", "proveedor", "fecha")):
            analisis.avisos.append(f"Fila de costo incompleta: {clave}")
            continue

        try:
            fecha = _a_fecha(fila.get("fecha"), "fecha", clave)
            costo = _a_decimal(fila.get("costo"), "costo", clave)
            proveedor_nombre = str(fila["proveedor"]).strip()
            origen = str(fila["origen"]).strip()
            destino = str(fila.get("destino", "")).strip()
            equipo = str(fila.get("equipo", "")).strip().lower()
        except ValueError as exc:
            analisis.cambios.append(
                Cambio(folio=clave, tipo="error", mensaje=str(exc))
            )
            continue

        proveedor = Proveedor.objects.filter(nombre=proveedor_nombre).first()
        existente = None
        if proveedor:
            existente = CostoProveedor.objects.filter(
                origen=origen, destino=destino, equipo=equipo,
                proveedor=proveedor, fecha=fecha,
            ).first()

        if existente is None:
            analisis.cambios.append(
                Cambio(
                    folio=clave,
                    tipo="crear",
                    campos={"costo": (None, costo)},
                )
            )
        elif existente.costo != costo:
            analisis.cambios.append(
                Cambio(
                    folio=clave,
                    tipo="actualizar",
                    campos={"costo": (existente.costo, costo)},
                )
            )
        else:
            analisis.cambios.append(Cambio(folio=clave, tipo="sin_cambios"))

    return analisis
