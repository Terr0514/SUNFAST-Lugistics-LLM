"""Filtros de plantilla propios de la app ingest."""

from django import template

register = template.Library()


@register.filter
def dict_get(mapping, key):
    """Accede a una clave cuyo nombre es dinámico.

    Las plantillas de Django resuelven `obj.attr` de forma literal, así que
    `row.data.column` buscaría la clave "column" y no el valor de la variable.
    Este filtro permite `row.data|dict_get:column`.
    """
    if mapping is None:
        return None
    try:
        return mapping.get(key)
    except AttributeError:
        return None
