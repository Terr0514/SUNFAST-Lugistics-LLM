"""Aplicación ASGI unificada: la web de Django y el servidor MCP juntos.

Por qué un solo proceso
=======================

Render (plan gratuito) da **un** servicio web. Django y el servidor MCP son
dos aplicaciones ASGI distintas, así que se montan en una sola:

    /       → Django  (listado de viajes, importar/exportar, admin)
    /mcp    → servidor MCP para Claude
    /salud  → comprobación de vida, sin autenticación

Por qué no se envuelve en otra Starlette
=======================================

La primera versión montaba la app del MCP dentro de un ``Starlette`` propio
con ``Mount``. Fallaba con *"Task group is not initialized"*: el ``Mount``
crea una sub-aplicación cuyo *lifespan* no se ejecuta, y el gestor de
sesiones del MCP nunca llega a arrancar.

La forma correcta es dejar que la app del MCP sea la aplicación principal y
declararle la web de Django como ruta. Así su ciclo de vida se ejecuta y el
gestor de sesiones arranca.
"""

from __future__ import annotations

import os

# Django debe configurarse antes de importar nada que toque sus modelos.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sunfastllm.settings")

from django.core.asgi import get_asgi_application  # noqa: E402

django_app = get_asgi_application()

from starlette.responses import JSONResponse  # noqa: E402
from starlette.routing import Mount  # noqa: E402

from mcp_sunfast.server_http import AutenticacionMiddleware, mcp  # noqa: E402


# /salud se registra como ruta propia del servidor MCP. Debe declararse antes
# de construir la app, porque `custom_route` la añade en el momento. El
# middleware de autenticación la deja pasar sin token, para que el health
# check del hosting funcione sin credenciales.
@mcp.custom_route("/salud", methods=["GET"])
async def _salud(request):
    """Comprobación de vida del servicio. No devuelve datos."""
    return JSONResponse({"estado": "ok", "servicio": "sunfast"})


def construir_app():
    """Crea la aplicación ASGI completa.

    Es una fábrica y no una constante porque el gestor de sesiones del MCP
    solo puede arrancar una vez por instancia: quien necesite arrancarlo más
    de una vez (las pruebas, sin ir más lejos) tiene que pedir una app nueva.
    """
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        host="0.0.0.0",
        json_response=True,
    )

    # La web de Django, en la raíz. Se monta al final para no tapar /mcp.
    app.router.routes.append(Mount("/", app=django_app))

    app.add_middleware(AutenticacionMiddleware)
    return app


app = construir_app()

# Nombre que espera la mayoría de servidores ASGI.
application = app
