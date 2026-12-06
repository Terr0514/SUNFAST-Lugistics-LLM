"""Pruebas de la configuración de base de datos según el entorno.

Lo que se comprueba aquí se rompió una vez: el parser ignoraba el query
string de la URL de conexión, así que descartaba el ``sslmode`` que pide el
servidor y, con el pooler de Neon, no desactivaba los cursores del lado del
servidor — que PgBouncer en modo transacción no admite.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from unittest import TestCase

RAIZ = Path(__file__).resolve().parent.parent

#: URL de ejemplo con la forma real de Neon (credenciales inventadas).
NEON_DIRECTO = (
    "postgresql://neondb_owner:npg_inventado@ep-cool-name-123456.us-east-2"
    ".aws.neon.tech/neondb?sslmode=require"
)
NEON_POOLER = (
    "postgresql://neondb_owner:npg_inventado@ep-cool-name-123456-pooler"
    ".us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require"
)


def config_con(database_url: str | None) -> dict:
    """Carga los ajustes en un proceso aparte y devuelve DATABASES.

    Se hace así porque los ajustes se evalúan al importar: no se pueden
    recargar dentro del mismo proceso de pruebas.
    """
    entorno = dict(os.environ)
    entorno["DJANGO_SETTINGS_MODULE"] = "sunfastllm.settings"
    entorno.pop("DATABASE_URL", None)
    # `is not None` en vez de truthiness: hay que poder pasar cadenas que
    # parecen vacías pero no lo son, como '""' o '   '.
    if database_url is not None:
        entorno["DATABASE_URL"] = database_url

    codigo = (
        "import django, json\n"
        "django.setup()\n"
        "from django.conf import settings as s\n"
        "d = s.DATABASES['default']\n"
        "salida = {\n"
        "  'engine': d['ENGINE'].split('.')[-1],\n"
        "  'host': d.get('HOST', ''),\n"
        "  'name': str(d.get('NAME', '')),\n"
        "  'user': d.get('USER', ''),\n"
        "  'conn_max_age': d.get('CONN_MAX_AGE'),\n"
        "  'health_checks': d.get('CONN_HEALTH_CHECKS'),\n"
        "  'disable_cursors': d.get('DISABLE_SERVER_SIDE_CURSORS'),\n"
        "  'options': d.get('OPTIONS', {}),\n"
        "}\n"
        "print('@@' + json.dumps(salida))\n"
    )

    r = subprocess.run(
        [sys.executable, "-c", codigo],
        capture_output=True, text=True, cwd=str(RAIZ), env=entorno,
    )
    for linea in r.stdout.splitlines():
        if linea.startswith("@@"):
            return json.loads(linea[2:])
    raise AssertionError(f"No se pudo leer la configuración:\n{r.stderr[-800:]}")


class SinDatabaseUrlTests(TestCase):
    def test_usa_sqlite(self):
        cfg = config_con(None)
        self.assertEqual(cfg["engine"], "sqlite3")
        self.assertTrue(cfg["name"].endswith("db.sqlite3"))


class PostgresDirectoTests(TestCase):
    def setUp(self):
        self.cfg = config_con(NEON_DIRECTO)

    def test_usa_postgres(self):
        self.assertEqual(self.cfg["engine"], "postgresql")

    def test_extrae_los_datos_de_la_url(self):
        self.assertEqual(self.cfg["name"], "neondb")
        self.assertEqual(self.cfg["user"], "neondb_owner")
        self.assertIn("ep-cool-name-123456", self.cfg["host"])

    def test_respeta_el_sslmode_de_la_url(self):
        self.assertEqual(self.cfg["options"]["sslmode"], "require")

    def test_no_desactiva_los_cursores(self):
        """Sin pooler, los cursores del servidor funcionan bien."""
        self.assertFalse(self.cfg["disable_cursors"])

    def test_cierra_conexiones_ociosas(self):
        """Neon corta las conexiones paradas; hay que reciclarlas antes."""
        self.assertEqual(self.cfg["conn_max_age"], 300)
        self.assertTrue(self.cfg["health_checks"])


class PostgresPoolerTests(TestCase):
    """El pooler de Neon usa PgBouncer en modo transacción."""

    def setUp(self):
        self.cfg = config_con(NEON_POOLER)

    def test_detecta_el_pooler(self):
        self.assertIn("-pooler.", self.cfg["host"])

    def test_desactiva_los_cursores_del_servidor(self):
        """Regresion: sin esto, las consultas fallan de forma intermitente."""
        self.assertTrue(
            self.cfg["disable_cursors"],
            "El pooler necesita DISABLE_SERVER_SIDE_CURSORS.",
        )

    def test_conserva_todos_los_parametros_de_la_url(self):
        """Antes se ignoraba el query string y se perdían estos valores."""
        self.assertEqual(self.cfg["options"]["sslmode"], "require")
        self.assertEqual(self.cfg["options"]["channel_binding"], "require")


class UrlsConRuidoTests(TestCase):
    """La URL debe tolerar comillas y espacios al pegarla en un panel.

    Regresion: un despliegue falló porque el valor llegó con comillas. Con
    ellas `urlparse` no reconoce el host, `HOST` queda vacío y psycopg
    intenta conectar por el socket Unix local:

        connection to server on socket "/var/run/postgresql/.s.PGSQL.5432"

    Un error que no apunta a la causa real, y que costó un rato de depuración.
    """

    def test_comillas_dobles(self):
        cfg = config_con(f'"{NEON_DIRECTO}"')
        self.assertEqual(cfg["engine"], "postgresql")
        self.assertEqual(cfg["name"], "neondb")
        self.assertIn("ep-cool-name-123456", cfg["host"])

    def test_comillas_simples(self):
        cfg = config_con(f"'{NEON_DIRECTO}'")
        self.assertEqual(cfg["engine"], "postgresql")
        self.assertEqual(cfg["name"], "neondb")

    def test_espacios_y_saltos_de_linea(self):
        cfg = config_con(f"\n   {NEON_DIRECTO}   \n")
        self.assertEqual(cfg["engine"], "postgresql")
        self.assertIn("ep-cool-name-123456", cfg["host"])

    def test_comillas_con_espacios_dentro(self):
        cfg = config_con(f'  "{NEON_DIRECTO}"  ')
        self.assertEqual(cfg["engine"], "postgresql")
        self.assertEqual(cfg["name"], "neondb")

    def test_la_url_limpia_sigue_funcionando(self):
        """El saneado no debe romper el caso normal."""
        cfg = config_con(NEON_DIRECTO)
        self.assertEqual(cfg["engine"], "postgresql")
        self.assertEqual(cfg["user"], "neondb_owner")

    def test_vacia_sigue_cayendo_a_sqlite(self):
        cfg = config_con('""')
        self.assertEqual(cfg["engine"], "sqlite3")
