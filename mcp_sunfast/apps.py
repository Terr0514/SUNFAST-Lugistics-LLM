"""Configuración de la app mcp_sunfast.

No define modelos: es una capa de acceso (servidor MCP y CLI) sobre los
modelos de `operacion`. Por eso no tiene migraciones.
"""

from django.apps import AppConfig


class McpSunfastConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "mcp_sunfast"
    verbose_name = "Servidor MCP"
