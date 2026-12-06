"""CLI del MCP de Sunfast Logistics.

    python -m mcp_sunfast login     iniciar sesión
    python -m mcp_sunfast estado    ver la sesión actual
    python -m mcp_sunfast salir     cerrar la sesión
    python -m mcp_sunfast servir    arrancar el servidor MCP por stdio
"""

from __future__ import annotations

import sys

from .arranque import configurar


def _login() -> int:
    from .sesion import DURACION, SinSesion, iniciar_sesion

    print("\n  Sunfast Logistics · inicio de sesión\n")
    try:
        sesion = iniciar_sesion()
    except SinSesion as exc:
        print(f"\n  ✗ {exc}\n", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\n\n  Cancelado.\n")
        return 130

    resumen = sesion.resumen()
    print(f"\n  ✓ Sesión iniciada\n")
    print(f"    Usuario : {resumen['usuario']}")
    print(f"    Nombre  : {resumen['nombre']}")
    print(f"    Rol     : {resumen['rol']}")
    if resumen["empresa"]:
        print(f"    Empresa : {resumen['empresa']}")
    print(f"\n    Puede ver costos y márgenes: "
          f"{'sí' if resumen['puede_ver_costos'] else 'no'}")
    print(f"    La sesión caduca en {DURACION.total_seconds() / 3600:.0f} horas.\n")
    print("  Ya puedes arrancar Claude Code en este proyecto.\n")
    return 0


def _estado() -> int:
    from .sesion import SinSesion, abrir_sesion, ARCHIVO_SESION

    try:
        sesion = abrir_sesion()
    except SinSesion as exc:
        print(f"\n  ✗ {exc}\n")
        return 1

    resumen = sesion.resumen()
    print(f"\n  Sesión activa ({ARCHIVO_SESION})\n")
    for clave, valor in resumen.items():
        print(f"    {clave:20} {valor}")
    print()
    return 0


def _salir() -> int:
    from .sesion import ARCHIVO_SESION, borrar

    if borrar():
        print(f"\n  ✓ Sesión cerrada. Se eliminó {ARCHIVO_SESION}.\n")
        return 0
    print("\n  No había ninguna sesión iniciada.\n")
    return 0


def _servir() -> int:
    from .server import main

    main()
    return 0


ACCIONES = {
    "login": _login,
    "entrar": _login,
    "estado": _estado,
    "salir": _salir,
    "logout": _salir,
    "servir": _servir,
    "serve": _servir,
}

AYUDA = """Uso: python -m mcp_sunfast <comando>

Comandos:
  login     Inicia sesión. Necesario antes de usar el MCP con Claude.
  estado    Muestra la sesión activa y sus permisos.
  salir     Cierra la sesión y elimina el token guardado.
  servir    Arranca el servidor MCP por stdio (lo llama Claude Code).
"""


def main() -> int:
    configurar()

    if len(sys.argv) < 2:
        print(AYUDA)
        return 2

    accion = ACCIONES.get(sys.argv[1].lower())
    if accion is None:
        print(f"\n  Comando desconocido: '{sys.argv[1]}'\n")
        print(AYUDA)
        return 2

    return accion()


if __name__ == "__main__":
    raise SystemExit(main())
