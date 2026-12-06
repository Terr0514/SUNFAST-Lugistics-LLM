"""Servidor MCP por HTTP, para Claude.ai y otras superficies remotas.

Diferencias con el modo stdio (``server.py``)
=============================================

| | stdio | HTTP |
|---|---|---|
| Dónde corre | tu Mac | un servidor con URL pública |
| Quién conecta | Claude Code, en local | la nube de Anthropic |
| Identidad | un archivo de sesión | un token por petición |
| Transporte | stdio | Streamable HTTP |

**Las herramientas son las mismas**: este módulo importa el registro de
``tools/consultas.py`` exactamente igual que el modo stdio, y resuelve el
usuario a partir del token en cada petición. Así el aislamiento por rol no
puede divergir entre los dos modos.

Requisitos de Claude.ai que se cumplen aquí:

* Transporte **Streamable HTTP** (el que define la especificación para
  servidores remotos), no SSE.
* Ruta ``/mcp``, que es la convención de Claude.
* Autenticación por **cabecera ``Authorization: Bearer``**. Claude lo llama
  "token estático" y lo soporta en todos los planes.
* Responde **401** cuando falta el token, que es lo que dispara el flujo de
  autenticación en el cliente.
"""

from __future__ import annotations

import contextvars
import sys

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from asgiref.sync import sync_to_async
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse
from starlette.routing import Route

from .arranque import configurar

configurar()

from .tokens import TokenInvalido, TokenAcceso  # noqa: E402
from .tools import consultas  # noqa: E402

# Identidad de la petición en curso. Se usa una variable de contexto en vez de
# un estado global para que dos peticiones simultáneas no se pisen.
_usuario_actual: contextvars.ContextVar = contextvars.ContextVar(
    "usuario_mcp", default=None
)


class AutenticacionMiddleware(BaseHTTPMiddleware):
    """Exige un token válido y resuelve el usuario de la petición.

    Se implementa como middleware de Starlette (y no con el ``TokenVerifier``
    del SDK) porque Claude.ai usa un **token estático**: no hay servidor OAuth
    que descubrir, así que el flujo de descubrimiento sobra. Lo que hace falta
    es leer una cabecera y validarla.

    Importante: solo protege las rutas del MCP. Cuando esta app se monta
    junto a la web de Django (``sunfastllm/asgi_unificado.py``), el middleware
    se aplica a *todo* el ASGI, así que sin el filtro de ``RUTAS_PROTEGIDAS``
    la web entera —incluido ``/admin/``— devolvería 401.
    """

    #: Rutas del MCP que exigen token.
    RUTAS_PROTEGIDAS = ("/mcp",)

    async def dispatch(self, request, call_next):
        # Todo lo que no sea el MCP lo gestiona su propia aplicación, con su
        # autenticación (sesiones de Django, en el caso de la web).
        if not request.url.path.startswith(self.RUTAS_PROTEGIDAS):
            return await call_next(request)

        cabecera = request.headers.get("authorization", "")
        esquema, _, token = cabecera.partition(" ")

        if esquema.lower() != "bearer" or not token.strip():
            return JSONResponse(
                {
                    "error": "no_autenticado",
                    "mensaje": (
                        "Falta el token de acceso. Envíalo en la cabecera "
                        "'Authorization: Bearer <token>'."
                    ),
                },
                status_code=401,
                # El cliente MCP usa esto para saber que debe autenticarse.
                headers={"WWW-Authenticate": "Bearer"},
            )

        try:
            # El ORM de Django es síncrono y este middleware es async. Sin
            # sync_to_async, Django lanza SynchronousOnlyOperation en cada
            # petición. thread_sensitive=True ejecuta el acceso a la base de
            # datos en el mismo hilo que el resto del ORM.
            registro = await sync_to_async(
                TokenAcceso.resolver, thread_sensitive=True
            )(token)
        except TokenInvalido as exc:
            return JSONResponse(
                {"error": "token_invalido", "mensaje": str(exc)},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )

        # La identidad queda disponible para las herramientas de esta petición.
        marcador = _usuario_actual.set(registro)
        try:
            return await call_next(request)
        finally:
            _usuario_actual.reset(marcador)


def usuario_de_la_peticion():
    """Usuario autenticado de la petición en curso, o None."""
    registro = _usuario_actual.get()
    return registro.usuario if registro else None


mcp = MCPServer(
    name="sunfast",
    title="Sunfast Logistics",
    version="1.0.0",
    instructions=(
        "Acceso a la operación de transporte de Sunfast Logistics: viajes, "
        "catálogo de tarifas de proveedor y análisis de márgenes.\n\n"
        "Los importes están en pesos mexicanos y las fechas en formato ISO "
        "(AAAA-MM-DD). El margen objetivo de la empresa es del 12%: por debajo "
        "de ese umbral, un viaje se considera con margen insuficiente.\n\n"
        "El alcance de lo que puedes consultar depende del token con el que se "
        "conectó el usuario. Empieza por llamar a quien_soy para saber qué "
        "permisos tiene esta sesión antes de dar por hecho que puede ver "
        "costos o márgenes."
    ),
)


def _protegida(fn):
    """Inyecta la identidad de la petición y traduce los errores.

    Las herramientas de ``tools/consultas.py`` reciben la sesión como primer
    argumento. Aquí se construye a partir del usuario autenticado en la
    cabecera, así que el modelo nunca puede elegir de quién son los datos.

    Se declara ``async`` y ejecuta el trabajo en un hilo aparte: así el
    resultado es una corrutina que el SDK espera, pero el acceso al ORM no
    ocurre en el bucle de eventos (Django lo prohibiría).
    """

    async def envoltura(*args, **kwargs):
        usuario = usuario_de_la_peticion()
        if usuario is None:
            # No debería ocurrir: el middleware ya lo comprobó.
            raise ToolError("No hay una sesión autenticada en esta petición.")

        from .sesion import Sesion

        sesion = Sesion(usuario=usuario, creada="")
        if sesion.perfil is None:
            raise ToolError("La cuenta no tiene un perfil asignado.")

        def ejecutar():
            try:
                return fn(sesion, *args, **kwargs)
            except consultas.ErrorHerramienta as exc:
                raise ToolError(str(exc)) from exc

        return await sync_to_async(ejecutar, thread_sensitive=True)()

    envoltura.__name__ = fn.__name__
    envoltura.__doc__ = fn.__doc__
    return envoltura


# ------------------------------------------------------------------ lectura


@mcp.tool()
async def quien_soy() -> dict:
    """Indica con qué usuario se conectó y qué puede hacer.

    Útil para comprobar los permisos antes de intentar una operación.
    """
    return await _protegida(consultas.quien_soy)()


@mcp.tool()
async def buscar_viajes(
    empresa: str | None = None,
    estado: str | None = None,
    origen: str | None = None,
    destino: str | None = None,
    folio: str | None = None,
    limite: int = 20,
) -> dict:
    """Busca viajes por empresa, estado, ruta o folio.

    Devuelve una lista de viajes con sus datos. Si el token pertenece a un
    usuario con rol cliente, el resultado solo incluye los viajes de su
    empresa y sin los campos internos (proveedor y costo).

    Args:
        empresa: Nombre exacto de la empresa, por ejemplo "Agrícola Demo Uno".
        estado: por_confirmar, en_transito, entregado o facturado.
        origen: Texto a buscar en el origen (coincidencia parcial).
        destino: Texto a buscar en el destino (coincidencia parcial).
        folio: Texto a buscar en el folio (coincidencia parcial).
        limite: Máximo de viajes a devolver (1-100). Por defecto 20.
    """
    return await _protegida(consultas.buscar_viajes)(
        empresa=empresa, estado=estado, origen=origen, destino=destino,
        folio=folio, limite=limite,
    )


@mcp.tool()
async def obtener_viaje(folio: str) -> dict:
    """Devuelve el detalle completo de un viaje, incluidos sus documentos.

    Para usuarios del equipo incluye además el margen, la utilidad y las
    discrepancias entre el costo declarado y el catálogo de tarifas.

    Args:
        folio: Folio del viaje, por ejemplo "20418".
    """
    return await _protegida(consultas.obtener_viaje)(folio=folio)


@mcp.tool()
async def analizar_margenes(umbral: float | None = None) -> dict:
    """Analiza los márgenes de todos los viajes y señala los que van por debajo.

    Solo disponible para usuarios del equipo: se basa en los costos de
    proveedor, que son información interna.

    Args:
        umbral: Margen mínimo aceptable como fracción (0.12 = 12%).
    """
    return await _protegida(consultas.analizar_margenes)(umbral=umbral)


@mcp.tool()
async def listar_catalogo(
    origen: str | None = None,
    destino: str | None = None,
    equipo: str | None = None,
) -> dict:
    """Lista las tarifas de proveedor registradas, con su vigencia.

    Solo disponible para usuarios del equipo.

    Args:
        origen: Texto a buscar en el origen.
        destino: Texto a buscar en el destino.
        equipo: seco o refrigerado.
    """
    return await _protegida(consultas.listar_catalogo)(
        origen=origen, destino=destino, equipo=equipo
    )


@mcp.tool()
async def rutas_problematicas() -> dict:
    """Rutas usadas por algún viaje que no están en el catálogo de tarifas.

    Solo disponible para el equipo.
    """
    return await _protegida(consultas.rutas_problematicas)()


# ---------------------------------------------------------------- escritura


@mcp.tool()
async def crear_viaje(
    folio: str,
    empresa: str,
    origen: str,
    destino: str,
    equipo: str,
    producto: str,
    fecha_carga: str,
    precio_cliente: float,
    estado: str = "por_confirmar",
    fecha_entrega: str | None = None,
    unidad: str | None = None,
    operador: str | None = None,
    factura: str | None = None,
    proveedor: str | None = None,
    costo_proveedor: float | None = None,
) -> dict:
    """Crea un viaje nuevo.

    El folio debe ser único: si ya existe, falla. Comprueba antes con
    buscar_viajes que el folio no esté en uso.

    Los parámetros proveedor y costo_proveedor son información interna: solo
    los puede indicar un usuario del equipo, y deben ir juntos.

    Args:
        folio: Identificador único del viaje.
        empresa: Nombre exacto de la empresa cliente.
        origen: Ciudad de origen.
        destino: Ciudad de destino.
        equipo: seco o refrigerado.
        producto: Qué se transporta.
        fecha_carga: Fecha de carga en formato AAAA-MM-DD.
        precio_cliente: Precio cobrado al cliente, sin símbolos ni comas.
        estado: por_confirmar, en_transito, entregado o facturado.
        fecha_entrega: Fecha de entrega en formato AAAA-MM-DD.
        unidad: Número económico de la unidad.
        operador: Nombre del operador.
        factura: Número de factura.
        proveedor: Nombre del proveedor (interno).
        costo_proveedor: Costo del proveedor (interno).
    """
    return await _protegida(consultas.crear_viaje)(
        folio=folio, empresa=empresa, origen=origen, destino=destino,
        equipo=equipo, producto=producto, fecha_carga=fecha_carga,
        precio_cliente=precio_cliente, estado=estado, fecha_entrega=fecha_entrega,
        unidad=unidad, operador=operador, factura=factura, proveedor=proveedor,
        costo_proveedor=costo_proveedor,
    )


@mcp.tool()
async def actualizar_viaje(
    folio: str,
    empresa: str | None = None,
    estado: str | None = None,
    origen: str | None = None,
    destino: str | None = None,
    equipo: str | None = None,
    producto: str | None = None,
    fecha_carga: str | None = None,
    fecha_entrega: str | None = None,
    unidad: str | None = None,
    operador: str | None = None,
    factura: str | None = None,
    precio_cliente: float | None = None,
    proveedor: str | None = None,
    costo_proveedor: float | None = None,
) -> dict:
    """Actualiza los campos indicados de un viaje existente.

    Solo se modifican los campos que se pasen; el resto queda igual. Consulta
    antes el viaje con obtener_viaje y confirma con el usuario los cambios de
    precio o de costo, que afectan al margen.

    Args:
        folio: Folio del viaje a modificar.
        empresa: Nuevo nombre de empresa.
        estado: por_confirmar, en_transito, entregado o facturado.
        origen: Ciudad de origen.
        destino: Ciudad de destino.
        equipo: seco o refrigerado.
        producto: Qué se transporta.
        fecha_carga: Fecha de carga en formato AAAA-MM-DD.
        fecha_entrega: Fecha de entrega en formato AAAA-MM-DD.
        unidad: Número económico de la unidad.
        operador: Nombre del operador.
        factura: Número de factura.
        precio_cliente: Nuevo precio al cliente.
        proveedor: Nombre del proveedor (interno, solo equipo).
        costo_proveedor: Nuevo costo del proveedor (interno, solo equipo).
    """
    campos = {
        "empresa": empresa, "estado": estado, "origen": origen,
        "destino": destino, "equipo": equipo, "producto": producto,
        "fecha_carga": fecha_carga, "fecha_entrega": fecha_entrega,
        "unidad": unidad, "operador": operador, "factura": factura,
        "precio_cliente": precio_cliente, "proveedor": proveedor,
        "costo_proveedor": costo_proveedor,
    }
    return await _protegida(consultas.actualizar_viaje)(
        folio=folio, **{k: v for k, v in campos.items() if v is not None}
    )


# ------------------------------------------------------------------ app


async def _salud(request):
    """Comprobación de vida. Sin datos ni autenticación."""
    return JSONResponse({"estado": "ok", "servicio": "sunfast-mcp"})


def crear_app():
    """Devuelve la aplicación ASGI lista para servir.

    Se expone como fábrica para que uvicorn pueda cargarla con
    ``--factory`` y el módulo no arranque nada al importarlo.
    """
    app = mcp.streamable_http_app(
        streamable_http_path="/mcp",
        host="0.0.0.0",
        # JSON plano en lugar de SSE. Importa porque los túneles rápidos de
        # Cloudflare (trycloudflare.com) no soportan text/event-stream: con
        # SSE activo, el túnel devolvería errores intermitentes. Claude
        # acepta ambos formatos, así que no se pierde nada.
        json_response=True,
    )
    app.add_middleware(AutenticacionMiddleware)
    app.router.routes.append(Route("/salud", _salud))
    return app


def main() -> None:
    """Arranca el servidor HTTP con uvicorn."""
    import uvicorn

    host = "0.0.0.0"
    puerto = int(sys.argv[1]) if len(sys.argv) > 1 else 8080

    print(f"\n  Sunfast MCP escuchando en http://{host}:{puerto}/mcp\n", file=sys.stderr)
    uvicorn.run(crear_app(), host=host, port=puerto, log_level="info")


if __name__ == "__main__":
    main()
