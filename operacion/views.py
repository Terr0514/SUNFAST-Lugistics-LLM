"""Vistas de operación: listado, detalle y el ciclo exportar/importar."""

from __future__ import annotations

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods, require_POST

from .exportacion import (
    exportar_documentos_csv,
    exportar_json,
    exportar_viajes_csv,
    nombre_archivo,
)
from .importacion import ErrorImportacion, analizar, aplicar
from .models import Viaje
from .services import resumen_margenes, rutas_sin_tarifa, tarifas_vencidas

# Claves de sesión donde se guarda el archivo pendiente de confirmar.
SESION_CONTENIDO = "importacion_contenido"
SESION_NOMBRE = "importacion_nombre"


def _perfil(request):
    return getattr(request.user, "perfil", None)


@login_required
def listado(request):
    """Listado de viajes, ya filtrado por rol."""
    if _perfil(request) is None:
        return render(request, "operacion/sin_acceso.html", status=403)

    viajes = Viaje.objects.visible_para(request.user)
    datos = {
        "viajes": viajes,
        "es_equipo": _perfil(request).es_equipo,
        "rutas_sin_tarifa": rutas_sin_tarifa(),
        "tarifas_vencidas": tarifas_vencidas()[:5],
    }
    return render(request, "operacion/listado.html", datos)


@login_required
def detalle(request, folio: str):
    """Ficha de un viaje."""
    perfil = _perfil(request)
    if perfil is None:
        return render(request, "operacion/sin_acceso.html", status=403)

    visible = Viaje.objects.visible_para(request.user)
    # El queryset del cliente es una lista de ViajePublico; el del equipo, un
    # queryset. Se unifica buscando por folio y comprobando que esté permitido.
    if perfil.es_equipo:
        viaje = get_object_or_404(Viaje, folio=folio)
    else:
        candidatos = [v for v in visible if v.folio == folio]
        if not candidatos:
            return render(request, "operacion/sin_acceso.html", status=404)
        viaje = candidatos[0]

    return render(
        request,
        "operacion/detalle.html",
        {"viaje": viaje, "es_equipo": perfil.es_equipo},
    )


# ------------------------------------------------------------- exportar


@login_required
def descargar(request, formato: str):
    """Descarga los datos visibles para el usuario, en el formato pedido."""
    if _perfil(request) is None:
        return render(request, "operacion/sin_acceso.html", status=403)

    if formato == "json":
        contenido = exportar_json(request.user)
        tipo = "application/json"
        archivo = nombre_archivo("viajes", "json")
    elif formato == "csv":
        contenido = exportar_viajes_csv(request.user)
        tipo = "text/csv"
        archivo = nombre_archivo("viajes", "csv")
    elif formato == "documentos-csv":
        contenido = exportar_documentos_csv(request.user)
        tipo = "text/csv"
        archivo = nombre_archivo("documentos", "csv")
    else:
        return HttpResponse("Formato no soportado.", status=404)

    respuesta = HttpResponse(contenido, content_type=f"{tipo}; charset=utf-8")
    respuesta["Content-Disposition"] = f'attachment; filename="{archivo}"'
    return respuesta


# ------------------------------------------------------------- importar


@login_required
@require_http_methods(["GET", "POST"])
def importar(request):
    """Sube un archivo, lo analiza y muestra la vista previa.

    No escribe nada aquí: el análisis se guarda en la sesión y la escritura
    ocurre en ``confirmar_importacion``.
    """
    if _perfil(request) is None:
        return render(request, "operacion/sin_acceso.html", status=403)

    if request.method == "GET":
        return render(
            request,
            "operacion/importar.html",
            {
                "pendiente": request.session.get(SESION_NOMBRE),
                "es_equipo": _perfil(request).es_equipo,
            },
        )

    subido = request.FILES.get("archivo")
    if subido is None:
        messages.error(request, "Selecciona un archivo .csv o .json.")
        return redirect("operacion:importar")

    try:
        contenido = subido.read().decode("utf-8-sig")
    except UnicodeDecodeError:
        messages.error(
            request,
            "No se pudo leer el archivo. Comprueba que está en UTF-8.",
        )
        return redirect("operacion:importar")

    try:
        analisis = analizar(contenido, subido.name)
    except ErrorImportacion as exc:
        messages.error(request, str(exc))
        return redirect("operacion:importar")

    # El archivo se guarda en la sesión para aplicarlo tras la confirmación.
    request.session[SESION_CONTENIDO] = contenido
    request.session[SESION_NOMBRE] = subido.name

    return render(
        request,
        "operacion/importar.html",
        {
            "analisis": analisis,
            "resumen": analisis.resumen,
            "nombre_archivo": subido.name,
            "es_equipo": _perfil(request).es_equipo,
        },
    )


@login_required
@require_POST
def confirmar_importacion(request):
    """Aplica los cambios que se mostraron en la vista previa."""
    if _perfil(request) is None:
        return render(request, "operacion/sin_acceso.html", status=403)

    contenido = request.session.get(SESION_CONTENIDO)
    nombre = request.session.get(SESION_NOMBRE)
    if not contenido or not nombre:
        messages.error(request, "No hay ninguna importación pendiente.")
        return redirect("operacion:importar")

    try:
        analisis = analizar(contenido, nombre)
        resultado = aplicar(analisis, contenido, nombre)
    except ErrorImportacion as exc:
        messages.error(request, str(exc))
        return redirect("operacion:importar")

    request.session.pop(SESION_CONTENIDO, None)
    request.session.pop(SESION_NOMBRE, None)

    messages.success(
        request,
        f"Importación aplicada: {resultado.creados} creados, "
        f"{resultado.actualizados} actualizados, {resultado.borrados} borrados, "
        f"{resultado.documentos_creados} documentos nuevos.",
    )
    return redirect("operacion:listado")


@login_required
@require_POST
def cancelar_importacion(request):
    """Descarta la importación pendiente."""
    request.session.pop(SESION_CONTENIDO, None)
    request.session.pop(SESION_NOMBRE, None)
    messages.info(request, "Importación cancelada. No se cambió nada.")
    return redirect("operacion:listado")
