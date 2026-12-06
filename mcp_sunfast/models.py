"""Modelos de la app mcp_sunfast.

El único modelo es ``TokenAcceso``, que vive en ``tokens.py`` (junto a la
lógica de hashing y validación). Se reexporta aquí para que Django lo
descubra al generar migraciones.
"""

from .tokens import TokenAcceso

__all__ = ["TokenAcceso"]
