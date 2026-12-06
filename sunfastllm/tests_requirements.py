"""Comprueba que requirements.txt sirva para desplegar.

Aquí se colaron dos fallos que solo aparecen en el build del hosting:

1. Una línea `Resolved N packages` de uv, escrita en el archivo al
   generarlo sin `--quiet`. `pip install` la leía como si fuera un paquete
   y abortaba toda la instalación.
2. Faltaba `psycopg`, porque `uv export` sin `--extra produccion` deja
   fuera las dependencias opcionales. Django arrancaba sin driver de
   Postgres y no podía conectar con la base de datos.

Las dos cosas se detectan aquí, sin necesidad de desplegar para averiguarlo.
"""

from __future__ import annotations

import re
from pathlib import Path

from django.test import TestCase

RAIZ = Path(__file__).resolve().parent.parent
REQUIREMENTS = RAIZ / "requirements.txt"
PYPROJECT = RAIZ / "pyproject.toml"

#: Línea válida de requirements: paquete, comentario, opción o continuación.
LINEA_VALIDA = re.compile(
    r"^\s*("
    r"#.*"                          # comentario
    r"|[a-zA-Z0-9][a-zA-Z0-9._-]*"  # nombre de paquete
    r"(\[[a-zA-Z0-9,._ -]+\])?"     # extras, p. ej. [binary]
    r"([=<>!~]=?[^;]+)?"            # versión
    r"(\s*;.*)?"                    # marcador de entorno
    r"|-r.*|--.*"                   # opciones de pip
    r")\s*$"
)

#: Paquetes sin los que el despliegue no funciona.
IMPRESCINDIBLES = {
    "django": "el framework",
    "psycopg": "el driver de Postgres (Neon)",
    "psycopg-binary": "el binario del driver de Postgres",
    "mcp": "el SDK del servidor MCP",
    "uvicorn": "el servidor ASGI",
    "whitenoise": "sirve los estáticos en producción",
}


class RequirementsTests(TestCase):
    def setUp(self):
        if not REQUIREMENTS.exists():
            self.fail("No existe requirements.txt; Render no podría instalar nada.")
        self.lineas = REQUIREMENTS.read_text(encoding="utf-8").splitlines()

    def test_sin_lineas_de_progreso_de_uv(self):
        """Regresion: 'Resolved N packages' rompía el pip install."""
        sospechosas = [
            (n, l)
            for n, l in enumerate(self.lineas, 1)
            if re.match(r"^\s*(Resolved|Downloading|Installing|Prepared)\b", l)
        ]
        self.assertEqual(
            sospechosas, [],
            f"Hay salida de uv dentro del archivo: {sospechosas}. "
            "Regenera con `uv export --quiet`.",
        )

    def test_todas_las_lineas_son_validas(self):
        """Una sola línea mal formada aborta el pip install completo."""
        invalidas = [
            (n, l)
            for n, l in enumerate(self.lineas, 1)
            if l.strip() and not LINEA_VALIDA.match(l)
        ]
        self.assertEqual(invalidas, [], f"Líneas que pip rechazaría: {invalidas}")

    def test_estan_los_paquetes_imprescindibles(self):
        """Regresion: sin --extra produccion faltaba psycopg."""
        texto = "\n".join(self.lineas).lower()
        for paquete, motivo in IMPRESCINDIBLES.items():
            with self.subTest(paquete=paquete):
                self.assertIn(
                    paquete,
                    texto,
                    f"Falta '{paquete}' ({motivo}). Regenera el archivo con "
                    "`uv export --extra produccion`.",
                )

    def test_no_hay_versiones_sin_fijar(self):
        """Todo pinnado: un despliegue debe ser reproducible."""
        sueltas = [
            l.strip()
            for l in self.lineas
            if l.strip() and not l.strip().startswith(("#", "-"))
            and "==" not in l and ";" not in l
        ]
        self.assertEqual(sueltas, [], f"Sin versión fija: {sueltas}")

    def test_pyproject_declara_el_driver_de_postgres(self):
        """El extra de producción debe seguir existiendo."""
        self.assertTrue(PYPROJECT.exists())
        texto = PYPROJECT.read_text(encoding="utf-8")
        self.assertIn("produccion", texto)
        self.assertIn("psycopg", texto)
