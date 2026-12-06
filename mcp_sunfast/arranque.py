"""Arranque de Django para el proceso del servidor MCP.

El MCP corre como proceso aparte del servidor web, así que necesita
configurar Django por su cuenta antes de tocar modelos. Este módulo
centraliza eso: importarlo garantiza que ``django.setup()`` ya se ejecutó.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_CONFIGURADO = False

# La raíz del proyecto es el directorio que contiene manage.py.
RAIZ = Path(__file__).resolve().parent.parent


def configurar() -> None:
    """Inicializa Django una sola vez. Repetir la llamada no hace nada."""
    global _CONFIGURADO
    if _CONFIGURADO:
        return

    if str(RAIZ) not in sys.path:
        sys.path.insert(0, str(RAIZ))

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "sunfastllm.settings")

    import django

    django.setup()
    _CONFIGURADO = True
