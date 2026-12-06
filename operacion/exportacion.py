"""Exportación de viajes y documentos a JSON y CSV.

Formato de ida y vuelta
=======================

La idea es que un usuario pueda **descargar → editar → resubir**. Eso impone
dos reglas al formato:

1. **Nada derivado.** ``vigente_hasta`` (costos) o el margen se calculan solos;
   si se exportaran, el usuario los editaría y su cambio se ignoraría. No se
   exportan.
2. **Nada frágil.** Las fechas van en ISO 8601 (``2026-12-04``) y los folios
   como texto, para que Excel no los reinterpret.

Roles
=====

La exportación pasa por ``Viaje.objects.visible_para()``, igual que las vistas.
Un usuario con rol *cliente* descarga un archivo **sin** proveedor ni costo:
la exportación no puede ser una puerta trasera a lo que la vista oculta.
"""

from __future__ import annotations

import csv
import io
import json
from datetime import datetime

from .models import Documento, Viaje

# Marca de acción. Vacío = alta o actualización; "borrar" = eliminar.
ACCION_BORRAR = "borrar"

CAMPOS_VIAJE = (
    "folio",
    "empresa",
    "estado",
    "origen",
    "destino",
    "equipo",
    "producto",
    "fecha_carga",
    "fecha_entrega",
    "unidad",
    "operador",
    "gps_url",
    "factura",
    "precio_cliente",
)

#: Solo para quien puede ver datos internos.
CAMPOS_INTERNOS = ("proveedor", "costo_proveedor")

CAMPOS_DOCUMENTO = ("folio", "nombre", "url", "interno")

COLUMNA_ACCION = "_accion"


def _viajes_exportables(user):
    """Viajes que ``user`` puede exportar, ya filtrados por rol."""
    return Viaje.objects.visible_para(user)


def _es_publico(viaje) -> bool:
    """True si el objeto no trae datos internos (viene de ViajePublico)."""
    return not hasattr(viaje, "costo_proveedor")


def _nombre_empresa(viaje) -> str:
    """El nombre de la empresa, venga el objeto del modelo o de ViajePublico.

    ``ViajePublico`` solo trae ``empresa_id`` (no puede hacer join), así que
    se resuelve contra la tabla de empresas.
    """
    if hasattr(viaje, "empresa") and viaje.empresa is not None:
        return viaje.empresa.nombre
    from .models import Empresa

    return Empresa.objects.filter(pk=viaje.empresa_id).values_list(
        "nombre", flat=True
    ).first() or ""


def serializar_viaje(viaje, con_internos: bool) -> dict:
    fila = {
        "folio": viaje.folio,
        "empresa": _nombre_empresa(viaje),
        "estado": viaje.estado,
        "origen": viaje.origen,
        "destino": viaje.destino,
        "equipo": viaje.equipo,
        "producto": viaje.producto,
        "fecha_carga": viaje.fecha_carga.isoformat(),
        "fecha_entrega": (
            viaje.fecha_entrega.isoformat() if viaje.fecha_entrega else ""
        ),
        "unidad": viaje.unidad or "",
        "operador": viaje.operador or "",
        "gps_url": viaje.gps_url or "",
        "factura": viaje.factura or "",
        "precio_cliente": str(viaje.precio_cliente),
    }
    if con_internos:
        fila["proveedor"] = viaje.proveedor.nombre if viaje.proveedor else ""
        fila["costo_proveedor"] = (
            str(viaje.costo_proveedor) if viaje.costo_proveedor else ""
        )
    return fila


# --------------------------------------------------------------------- JSON


def exportar_json(user, incluir_documentos: bool = True) -> str:
    """JSON completo, con los documentos anidados en su viaje.

    Es el formato fiel: conserva los documentos, los tipos y las fechas tal
    cual. Pensado para editar en un editor de texto, no en Excel.
    """
    viajes = list(_viajes_exportables(user))
    con_internos = bool(viajes) and not _es_publico(viajes[0])

    salida = []
    for viaje in viajes:
        fila = serializar_viaje(viaje, con_internos=con_internos)

        # Los campos vacíos se omiten en JSON: un null explícito es más
        # ruidoso de leer y de editar que la ausencia de la clave.
        for clave in ("fecha_entrega", "unidad", "operador", "gps_url", "factura"):
            if not fila.get(clave):
                fila.pop(clave, None)

        if incluir_documentos:
            if con_internos:
                docs = viaje.documentos.all()
            else:
                # ViajePublico no tiene la relación inversa; se consulta por id
                # y se excluyen los internos.
                docs = Documento.objects.filter(
                    viaje_id=viaje.id, interno=False
                )
            fila["documentos"] = [
                {"nombre": d.nombre, "url": d.url, "interno": d.interno}
                for d in docs
            ]

        fila[COLUMNA_ACCION] = ""
        salida.append(fila)

    envoltorio = {
        "version": 1,
        "generado": datetime.now().isoformat(timespec="seconds"),
        "viajes": salida,
    }
    return json.dumps(envoltorio, ensure_ascii=False, indent=2)


# ---------------------------------------------------------------------- CSV


def exportar_viajes_csv(user) -> str:
    """CSV plano de viajes, sin documentos (no caben en columnas).

    Incluye la columna ``_accion`` para poder borrar filas: escribir
    ``borrar`` en esa columna elimina el viaje al resubir.
    """
    viajes = list(_viajes_exportables(user))
    con_internos = bool(viajes) and not _es_publico(viajes[0])

    campos = list(CAMPOS_VIAJE)
    if con_internos:
        campos += list(CAMPOS_INTERNOS)
    campos.append(COLUMNA_ACCION)

    buf = io.StringIO()
    # QUOTE_MINIMAL deja las comas de "Fresas, congeladas" entre comillas
    # pero no ensucia el resto del archivo.
    escritor = csv.DictWriter(buf, fieldnames=campos, lineterminator="\n")
    escritor.writeheader()

    for viaje in viajes:
        fila = serializar_viaje(viaje, con_internos=con_internos)
        fila[COLUMNA_ACCION] = ""
        escritor.writerow(fila)

    return buf.getvalue()


def exportar_documentos_csv(user) -> str:
    """CSV aparte con los documentos, enlazados por ``folio``.

    Va separado porque un viaje puede tener N documentos y el CSV es plano.
    El ``folio`` es la clave foránea que los vuelve a unir al importar.
    """
    buf = io.StringIO()
    escritor = csv.DictWriter(
        buf, fieldnames=list(CAMPOS_DOCUMENTO) + [COLUMNA_ACCION],
        lineterminator="\n",
    )
    escritor.writeheader()

    for doc in Documento.visibles_para(user).select_related("viaje"):
        escritor.writerow({
            "folio": doc.viaje.folio,
            "nombre": doc.nombre,
            "url": doc.url,
            "interno": "true" if doc.interno else "false",
            COLUMNA_ACCION: "",
        })

    return buf.getvalue()


# ------------------------------------------------------------------ nombres


def nombre_archivo(base: str, extension: str) -> str:
    """Nombre con marca de tiempo, para no sobrescribir descargas previas."""
    sello = datetime.now().strftime("%Y%m%d-%H%M")
    return f"{base}-{sello}.{extension}"
