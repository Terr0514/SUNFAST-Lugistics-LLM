"""Arranque del servidor MCP por HTTP.

    python -m mcp_sunfast.servir_http [puerto]

Por defecto escucha en el puerto 8080. Para exponerlo a Claude.ai hace falta
además un túnel HTTPS (ver README): Claude conecta desde su nube y exige el
puerto 443, así que el servidor local va detrás de un proxy inverso.
"""

from __future__ import annotations

import sys

from .arranque import configurar

configurar()

from .server_http import main  # noqa: E402

if __name__ == "__main__":
    main()
