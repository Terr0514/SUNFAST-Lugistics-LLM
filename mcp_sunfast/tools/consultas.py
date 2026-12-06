"""Herramientas MCP expuestas a Claude.

Cada función aquí es una herramienta que el modelo puede invocar. Todas
reciben la identidad autenticada por parámetro, no la leen de un estado
global: así el filtrado por rol es explícito y resulta imposible olvidarlo
en una herramienta nueva.

El filtrado reutiliza ``Viaje.objects.visible_para()``, exactamente la misma
barrera que usan las vistas web y las exportaciones. Un usuario con rol
*cliente* obtiene listas de ``ViajePublico``, que no tienen costo ni
proveedor: el dato nunca sale de la base de datos.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.db.models import Q

from operacion.exportacion import serializar_viaje
from operacion.models import (
    CostoProveedor,
    Documento,
    Empresa,
    Equipo,
    EstadoViaje,
    Proveedor,
    Viaje,
)
from operacion.services import analizar_viaje, resumen_margenes, rutas_sin_tarifa

# Tope de resultados por consulta: evita volcar la base entera al contexto.
MAX_RESULTADOS = 100


class ErrorHerramienta(Exception):
    """Error legible para el modelo. No es un fallo del servidor."""


# ------------------------------------------------------------------ helpers


def _a_fecha(valor, campo: str) -> date | None:
    if not valor:
        return None
    try:
        return date.fromisoformat(str(valor).strip())
    except ValueError:
        raise ErrorHerramienta(
            f"Fecha inválida en '{campo}': '{valor}'. Se espera AAAA-MM-DD."
        ) from None


def _a_decimal(valor, campo: str):
    if valor in (None, ""):
        return None
    try:
        return Decimal(str(valor).replace("$", "").replace(",", "").strip())
    except InvalidOperation:
        raise ErrorHerramienta(f"Número inválido en '{campo}': '{valor}'.") from None


def _empresa(nombre: str) -> Empresa:
    empresa = Empresa.objects.filter(nombre__iexact=nombre.strip()).first()
    if empresa is None:
        disponibles = ", ".join(Empresa.objects.values_list("nombre", flat=True))
        raise ErrorHerramienta(
            f"No existe la empresa '{nombre}'. Disponibles: {disponibles}"
        )
    return empresa


def _proveedor(nombre: str) -> Proveedor:
    proveedor = Proveedor.objects.filter(nombre__iexact=nombre.strip()).first()
    if proveedor is None:
        disponibles = ", ".join(Proveedor.objects.values_list("nombre", flat=True))
        raise ErrorHerramienta(
            f"No existe el proveedor '{nombre}'. Disponibles: {disponibles}"
        )
    return proveedor


def _estado(valor: str) -> str:
    equivalencias = {
        "por confirmar": EstadoViaje.POR_CONFIRMAR,
        "por_confirmar": EstadoViaje.POR_CONFIRMAR,
        "en tránsito": EstadoViaje.EN_TRANSITO,
        "en transito": EstadoViaje.EN_TRANSITO,
        "en_transito": EstadoViaje.EN_TRANSITO,
        "entregado": EstadoViaje.ENTREGADO,
        "facturado": EstadoViaje.FACTURADO,
    }
    estado = equivalencias.get(str(valor).strip().lower())
    if estado is None:
        validos = ", ".join(e.value for e in EstadoViaje)
        raise ErrorHerramienta(f"Estado desconocido: '{valor}'. Válidos: {validos}")
    return estado


def _equipo(valor: str) -> str:
    equipo = str(valor).strip().lower()
    if equipo not in {e.value for e in Equipo}:
        validos = ", ".join(e.value for e in Equipo)
        raise ErrorHerramienta(f"Equipo desconocido: '{valor}'. Válidos: {validos}")
    return equipo


def _exigir_equipo(sesion, accion: str) -> None:
    """Corta las acciones internas a quien no sea del equipo."""
    if not sesion.es_equipo:
        raise ErrorHerramienta(
            f"'{accion}' es una operación interna y tu usuario "
            f"({sesion.nombre_visible}, rol cliente) no puede realizarla."
        )


# ------------------------------------------------------------------ lectura


def buscar_viajes(
    sesion,
    empresa: str | None = None,
    estado: str | None = None,
    origen: str | None = None,
    destino: str | None = None,
    folio: str | None = None,
    limite: int = 20,
) -> dict:
    """Busca viajes aplicando los filtros indicados y el rol del usuario."""
    limite = max(1, min(int(limite or 20), MAX_RESULTADOS))

    # visible_para() es la barrera: devuelve ViajePublico para un cliente.
    visibles = Viaje.objects.visible_para(sesion.usuario)
    es_equipo = sesion.es_equipo

    if es_equipo:
        qs = visibles
        if empresa:
            qs = qs.filter(empresa=_empresa(empresa))
        if estado:
            qs = qs.filter(estado=_estado(estado))
        if origen:
            qs = qs.filter(origen__icontains=origen)
        if destino:
            qs = qs.filter(destino__icontains=destino)
        if folio:
            qs = qs.filter(folio__icontains=folio)
        total = qs.count()
        filas = [
            serializar_viaje(v, con_internos=True)
            for v in qs.select_related("empresa", "proveedor")[:limite]
        ]
    else:
        # El cliente recibe una lista, así que se filtra en memoria. Es
        # aceptable porque solo ve los viajes de su empresa; si creciera
        # mucho, convendría un queryset filtrado antes de serializar.
        filas = []
        for v in visibles:
            if empresa and v.empresa_id != _empresa(empresa).pk:
                continue
            if estado and v.estado != _estado(estado):
                continue
            if origen and origen.lower() not in v.origen.lower():
                continue
            if destino and destino.lower() not in v.destino.lower():
                continue
            if folio and folio.lower() not in v.folio.lower():
                continue
            filas.append(serializar_viaje(v, con_internos=False))
        total = len(filas)
        filas = filas[:limite]

    return {
        "total": total,
        "mostrados": len(filas),
        "puede_ver_costos": es_equipo,
        "viajes": filas,
    }


def obtener_viaje(sesion, folio: str) -> dict:
    """Devuelve un viaje por su folio, con sus documentos."""
    folio = str(folio).strip()
    if sesion.es_equipo:
        viaje = Viaje.objects.filter(folio=folio).select_related(
            "empresa", "proveedor"
        ).first()
        if viaje is None:
            raise ErrorHerramienta(f"No existe ningún viaje con folio '{folio}'.")
        datos = serializar_viaje(viaje, con_internos=True)
        datos["utilidad"] = (
            str(viaje.utilidad) if viaje.utilidad is not None else None
        )
        datos["margen_pct"] = (
            str(viaje.margen_pct) if viaje.margen_pct is not None else None
        )
        datos["documentos"] = [
            {"nombre": d.nombre, "url": d.url, "interno": d.interno}
            for d in viaje.documentos.all()
        ]
        datos["discrepancias"] = [
            {"tipo": d.tipo, "mensaje": d.mensaje} for d in analizar_viaje(viaje)
        ]
        return datos

    # Cliente: se busca entre lo que tiene permitido ver.
    for v in Viaje.objects.visible_para(sesion.usuario):
        if v.folio == folio:
            datos = serializar_viaje(v, con_internos=False)
            datos["documentos"] = [
                {"nombre": d.nombre, "url": d.url}
                for d in Documento.objects.filter(viaje_id=v.id, interno=False)
            ]
            return datos
    raise ErrorHerramienta(
        f"No existe ningún viaje con folio '{folio}' a tu nombre."
    )


def analizar_margenes(sesion, umbral: float | None = None) -> dict:
    """Panorama de márgenes. Solo para el equipo: se basa en los costos."""
    _exigir_equipo(sesion, "analizar_margenes")

    valor = Decimal(str(umbral)) if umbral is not None else None
    resumen = resumen_margenes(umbral=valor)

    return {
        "umbral": str(resumen.umbral),
        "total_viajes": resumen.total_viajes,
        "con_costo": resumen.con_costo,
        "utilidad_total": str(resumen.utilidad_total),
        "por_debajo_del_umbral": [
            {
                "folio": v.folio,
                "empresa": v.empresa.nombre,
                "precio_cliente": str(v.precio_cliente),
                "costo_proveedor": str(v.costo_proveedor),
                "margen_pct": str(v.margen_pct),
            }
            for v in resumen.por_debajo
        ],
        "sin_costo_registrado": [
            {"folio": v.folio, "empresa": v.empresa.nombre} for v in resumen.sin_costo
        ],
    }


def listar_catalogo(sesion, origen=None, destino=None, equipo=None) -> dict:
    """Catálogo de tarifas de proveedor. Solo para el equipo."""
    _exigir_equipo(sesion, "listar_catalogo")

    qs = CostoProveedor.objects.select_related("proveedor")
    if origen:
        qs = qs.filter(origen__icontains=origen)
    if destino:
        qs = qs.filter(destino__icontains=destino)
    if equipo:
        qs = qs.filter(equipo=_equipo(equipo))

    hoy = date.today()
    return {
        "total": qs.count(),
        "hoy": hoy.isoformat(),
        "tarifas": [
            {
                "proveedor": c.proveedor.nombre,
                "origen": c.origen,
                "destino": c.destino,
                "equipo": c.equipo,
                "costo": str(c.costo),
                "fecha": c.fecha.isoformat(),
                "vigente_hasta": c.vigente_hasta.isoformat(),
                "vigente_hoy": c.vigente_en(hoy),
            }
            for c in qs[:MAX_RESULTADOS]
        ],
    }


def rutas_problematicas(sesion) -> dict:
    """Rutas usadas por viajes que no están en el catálogo. Solo equipo."""
    _exigir_equipo(sesion, "rutas_problematicas")
    return {
        "rutas_sin_tarifa": [
            {"origen": o, "destino": d, "equipo": e}
            for o, d, e in rutas_sin_tarifa()
        ]
    }


def quien_soy(sesion) -> dict:
    """Identidad de la sesión y qué puede hacer con ella."""
    resumen = sesion.resumen()
    resumen["permisos"] = {
        "ver_costos_y_margenes": sesion.es_equipo,
        "ver_documentos_internos": sesion.es_equipo,
        "crear_y_actualizar_viajes": True,
        "borrar_viajes": False,
    }
    if sesion.perfil and sesion.perfil.empresa:
        resumen["viajes_visibles"] = Viaje.objects.filter(
            empresa=sesion.perfil.empresa
        ).count()
    else:
        resumen["viajes_visibles"] = Viaje.objects.count()
    return resumen


# ------------------------------------------------------------------ escritura


def crear_viaje(
    sesion,
    folio: str,
    empresa: str,
    origen: str,
    destino: str,
    equipo: str,
    producto: str,
    fecha_carga: str,
    precio_cliente: float | str,
    estado: str = "por_confirmar",
    fecha_entrega: str | None = None,
    unidad: str | None = None,
    operador: str | None = None,
    factura: str | None = None,
    proveedor: str | None = None,
    costo_proveedor: float | str | None = None,
) -> dict:
    """Crea un viaje. Los campos de proveedor y costo son internos."""
    folio = str(folio).strip()
    if not folio:
        raise ErrorHerramienta("El folio no puede estar vacío.")

    # Se comprueba antes de insertar para dar un error legible en vez de un
    # IntegrityError de la base de datos.
    if Viaje.objects.filter(folio=folio).exists():
        raise ErrorHerramienta(
            f"Ya existe un viaje con folio '{folio}'. Usa actualizar_viaje para "
            "modificarlo, o elige otro folio."
        )

    empresa_obj = _empresa(empresa)

    if not sesion.es_equipo and empresa_obj.pk != getattr(
        sesion.perfil, "empresa_id", None
    ):
        raise ErrorHerramienta(
            "Solo puedes crear viajes para tu propia empresa."
        )

    valores = {
        "empresa": empresa_obj,
        "origen": origen.strip(),
        "destino": destino.strip(),
        "equipo": _equipo(equipo),
        "producto": producto.strip(),
        "fecha_carga": _a_fecha(fecha_carga, "fecha_carga"),
        "fecha_entrega": _a_fecha(fecha_entrega, "fecha_entrega"),
        "estado": _estado(estado),
        "unidad": (unidad or "").strip() or None,
        "operador": (operador or "").strip() or None,
        "factura": (factura or "").strip() or None,
        "precio_cliente": _a_decimal(precio_cliente, "precio_cliente"),
    }

    if valores["fecha_carga"] is None:
        raise ErrorHerramienta("'fecha_carga' es obligatoria.")
    if valores["precio_cliente"] is None:
        raise ErrorHerramienta("'precio_cliente' es obligatorio.")
    if valores["fecha_entrega"] and valores["fecha_entrega"] < valores["fecha_carga"]:
        raise ErrorHerramienta(
            "La fecha de entrega no puede ser anterior a la de carga."
        )

    # Los datos internos solo los puede fijar el equipo.
    if proveedor or costo_proveedor:
        _exigir_equipo(sesion, "asignar proveedor o costo")
        if not proveedor or costo_proveedor is None:
            raise ErrorHerramienta(
                "Proveedor y costo van juntos: indica ambos o ninguno."
            )
        valores["proveedor"] = _proveedor(proveedor)
        valores["costo_proveedor"] = _a_decimal(costo_proveedor, "costo_proveedor")

    try:
        with transaction.atomic():
            viaje = Viaje.objects.create(folio=folio, **valores)
    except IntegrityError as exc:
        # La comprobación de arriba y el insert no son atómicos: otro proceso
        # pudo crear el folio entre medias. El mensaje es el mismo.
        raise ErrorHerramienta(
            f"Ya existe un viaje con folio '{folio}'."
        ) from exc

    return {
        "creado": True,
        "folio": viaje.folio,
        "mensaje": f"Viaje {viaje.folio} creado correctamente.",
        "viaje": obtener_viaje(sesion, viaje.folio),
    }


def actualizar_viaje(sesion, folio: str, **campos) -> dict:
    """Actualiza los campos indicados de un viaje existente.

    Solo se tocan los campos que llegan con valor; el resto se deja igual.
    """
    viaje = Viaje.objects.filter(folio=str(folio).strip()).first()
    if viaje is None:
        raise ErrorHerramienta(f"No existe ningún viaje con folio '{folio}'.")

    if not sesion.es_equipo and viaje.empresa_id != getattr(
        sesion.perfil, "empresa_id", None
    ):
        raise ErrorHerramienta("No puedes modificar viajes de otra empresa.")

    cambios: dict = {}
    internos_pedidos = {"proveedor", "costo_proveedor"} & set(campos)

    if internos_pedidos:
        _exigir_equipo(sesion, "modificar proveedor o costo")

    for campo, valor in campos.items():
        if valor is None:
            continue
        if campo == "empresa":
            cambios["empresa"] = _empresa(valor)
        elif campo == "estado":
            cambios["estado"] = _estado(valor)
        elif campo == "equipo":
            cambios["equipo"] = _equipo(valor)
        elif campo in ("fecha_carga", "fecha_entrega"):
            cambios[campo] = _a_fecha(valor, campo)
        elif campo == "precio_cliente":
            cambios[campo] = _a_decimal(valor, campo)
        elif campo == "proveedor":
            cambios["proveedor"] = _proveedor(valor)
        elif campo == "costo_proveedor":
            cambios["costo_proveedor"] = _a_decimal(valor, campo)
        elif campo in ("origen", "destino", "producto", "unidad", "operador", "factura"):
            cambios[campo] = str(valor).strip() or None
        else:
            raise ErrorHerramienta(
                f"Campo desconocido: '{campo}'. Se puede modificar: empresa, "
                "estado, origen, destino, equipo, producto, fecha_carga, "
                "fecha_entrega, unidad, operador, factura, precio_cliente, "
                "proveedor, costo_proveedor."
            )

    if not cambios:
        raise ErrorHerramienta("No se indicó ningún campo que actualizar.")

    # La restricción de la base exige que proveedor y costo vayan juntos.
    final_prov = cambios.get("proveedor", viaje.proveedor)
    final_costo = cambios.get("costo_proveedor", viaje.costo_proveedor)
    if (final_prov is None) != (final_costo is None):
        falta = "el proveedor" if final_prov is None else "el costo"
        raise ErrorHerramienta(
            f"El viaje quedaría con proveedor pero sin costo (o al revés): "
            f"falta {falta}. Indica los dos campos juntos, o ninguno. "
            f"Si el viaje aún no tenía proveedor, pásalos ambos en esta misma "
            f"llamada."
        )

    fecha_carga = cambios.get("fecha_carga", viaje.fecha_carga)
    fecha_entrega = cambios.get("fecha_entrega", viaje.fecha_entrega)
    if fecha_entrega and fecha_entrega < fecha_carga:
        raise ErrorHerramienta(
            "La fecha de entrega no puede ser anterior a la de carga."
        )

    anterior = {c: str(getattr(viaje, c)) for c in cambios if hasattr(viaje, c)}

    try:
        with transaction.atomic():
            for campo, valor in cambios.items():
                setattr(viaje, campo, valor)
            viaje.save()
    except IntegrityError as exc:
        # Lo más probable: el cambio dejaría proveedor y costo descuadrados,
        # o la entrega antes de la carga (restricciones de la tabla).
        raise ErrorHerramienta(
            "Los valores indicados no cumplen las reglas del modelo. Comprueba "
            "que proveedor y costo van juntos y que la entrega no es anterior "
            "a la carga."
        ) from exc

    return {
        "actualizado": True,
        "folio": viaje.folio,
        "campos_modificados": list(cambios.keys()),
        "antes": anterior,
        "mensaje": f"Viaje {viaje.folio} actualizado: {', '.join(cambios)}.",
    }
