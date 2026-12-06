"""Servidor MCP de Sunfast Logistics.

Expone los viajes, el catálogo de costos y el análisis de márgenes a Claude,
con la misma separación de roles que la web.

La sesión se resuelve **al arrancar**, no en cada herramienta: si no hay
login válido, el proceso termina con un mensaje claro en vez de arrancar un
servidor que no puede hacer nada.

Arranque:

    python -m mcp_sunfast login     # una vez, antes de la primera conversación
    claude                          # Claude Code inicia este servidor

Detalles de por qué el login es un comando previo y no una herramienta:
ver ``mcp_sunfast/sesion.py``.
"""

from __future__ import annotations

import sys

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from .arranque import configurar
from .sesion import SinSesion, abrir_sesion

configurar()  # Django listo antes de importar cualquier cosa que toque modelos

from .tools import consultas  # noqa: E402

# ------------------------------------------------------------------ sesión

# Se resuelve una vez al arrancar. Si falla, el servidor no arranca.
try:
    _SESION = abrir_sesion()
except SinSesion as exc:
    print(f"\n  ✗ No se puede iniciar el servidor MCP.\n\n  {exc}\n", file=sys.stderr)
    raise SystemExit(1) from exc


mcp = MCPServer(
    name="sunfast",
    title="Sunfast Logistics",
    version="1.0.0",
    instructions=(
        "Acceso a la operación de transporte de Sunfast Logistics: viajes, "
        "catálogo de tarifas de proveedor y análisis de márgenes.\n\n"
        f"Sesión iniciada como {_SESION.nombre_visible} "
        f"({_SESION.perfil.get_rol_display() if _SESION.perfil else 'sin perfil'}).\n\n"
        "Los importes están en pesos mexicanos y las fechas en formato ISO "
        "(AAAA-MM-DD). El margen objetivo de la empresa es del 12%: por debajo "
        "de ese umbral, un viaje se considera con margen insuficiente.\n\n"
        "Si el usuario tiene rol 'cliente', solo verá los viajes de su propia "
        "empresa y no tendrá acceso a costos de proveedor, márgenes ni "
        "documentos internos."
    ),
)


def _protegida(fn):
    """Convierte ErrorHerramienta en ToolError, para que el modelo lo lea bien.

    Sin esto, un error de validación llegaría al modelo como un fallo del
    servidor en vez de como un mensaje que puede corregir y reintentar.
    """

    def envoltura(*args, **kwargs):
        try:
            return fn(_SESION, *args, **kwargs)
        except consultas.ErrorHerramienta as exc:
            raise ToolError(str(exc)) from exc

    envoltura.__name__ = fn.__name__
    envoltura.__doc__ = fn.__doc__
    return envoltura


# ------------------------------------------------------------------ lectura


@mcp.tool()
def buscar_viajes(
    empresa: str | None = None,
    estado: str | None = None,
    origen: str | None = None,
    destino: str | None = None,
    folio: str | None = None,
    limite: int = 20,
) -> dict:
    """Busca viajes por empresa, estado, ruta o folio.

    Devuelve una lista de viajes con sus datos. Si la sesión es de un usuario
    con rol cliente, el resultado solo incluye los viajes de su empresa y sin
    los campos internos (proveedor y costo).

    Args:
        empresa: Nombre exacto de la empresa, por ejemplo "Agrícola Demo Uno".
        estado: por_confirmar, en_transito, entregado o facturado.
        origen: Texto a buscar en el origen (coincidencia parcial).
        destino: Texto a buscar en el destino (coincidencia parcial).
        folio: Texto a buscar en el folio (coincidencia parcial).
        limite: Máximo de viajes a devolver (1-100). Por defecto 20.
    """
    return _protegida(consultas.buscar_viajes)(
        empresa=empresa, estado=estado, origen=origen, destino=destino,
        folio=folio, limite=limite,
    )


@mcp.tool()
def obtener_viaje(folio: str) -> dict:
    """Devuelve el detalle completo de un viaje, incluidos sus documentos.

    Para usuarios del equipo incluye además el margen, la utilidad y las
    discrepancias detectadas entre el costo declarado y el catálogo de tarifas.

    Args:
        folio: Folio del viaje, por ejemplo "20418".
    """
    return _protegida(consultas.obtener_viaje)(folio=folio)


@mcp.tool()
def analizar_margenes(umbral: float | None = None) -> dict:
    """Analiza los márgenes de todos los viajes y señala los que van por debajo.

    Solo disponible para usuarios del equipo: se basa en los costos de
    proveedor, que son información interna.

    Args:
        umbral: Margen mínimo aceptable como fracción (0.12 = 12%). Si se
            omite, se usa el objetivo configurado de la empresa.
    """
    return _protegida(consultas.analizar_margenes)(umbral=umbral)


@mcp.tool()
def listar_catalogo(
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
    return _protegida(consultas.listar_catalogo)(
        origen=origen, destino=destino, equipo=equipo
    )


@mcp.tool()
def rutas_problematicas() -> dict:
    """Rutas usadas por algún viaje que no aparecen en el catálogo de tarifas.

    Útil para detectar viajes que no se pueden conciliar contra ninguna
    cotización de proveedor. Solo disponible para el equipo.
    """
    return _protegida(consultas.rutas_problematicas)()


@mcp.tool()
def quien_soy() -> dict:
    """Indica con qué usuario se inició sesión y qué puede hacer.

    Útil para comprobar los permisos de la sesión actual antes de intentar
    una operación.
    """
    return _protegida(consultas.quien_soy)()


# ---------------------------------------------------------------- escritura


@mcp.tool()
def crear_viaje(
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

    El folio debe ser único: si ya existe, falla. Antes de crearlo, comprueba
    con buscar_viajes que el folio no esté en uso.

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
    return _protegida(consultas.crear_viaje)(
        folio=folio, empresa=empresa, origen=origen, destino=destino,
        equipo=equipo, producto=producto, fecha_carga=fecha_carga,
        precio_cliente=precio_cliente, estado=estado, fecha_entrega=fecha_entrega,
        unidad=unidad, operador=operador, factura=factura, proveedor=proveedor,
        costo_proveedor=costo_proveedor,
    )


@mcp.tool()
def actualizar_viaje(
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
    antes el viaje con obtener_viaje para saber qué cambiar, y confirma con el
    usuario los cambios de precio o de costo, que afectan al margen.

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
    return _protegida(consultas.actualizar_viaje)(
        folio=folio, **{k: v for k, v in campos.items() if v is not None}
    )


def main() -> None:
    """Arranca el servidor por stdio (lo que espera Claude Code)."""
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
