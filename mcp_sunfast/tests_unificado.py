"""Pruebas de la app ASGI unificada (web de Django + servidor MCP).

Aquí vivieron dos bugs que solo se ven al montar las dos aplicaciones juntas:

1. Envolver la app del MCP en otra Starlette rompía su *lifespan* con
   "Task group is not initialized".
2. El middleware de autenticación, al aplicarse a todo el ASGI, hacía que
   ``/admin/`` y ``/operacion/`` devolvieran 401 en vez de redirigir al login.

Se comprueban ambos, más que cada ruta responde lo que debe.
"""

from __future__ import annotations

import asyncio
import json

from django.contrib.auth.models import User
from django.test import TestCase

from operacion.models import Empresa, Perfil, Rol


class RutasUnificadasTests(TestCase):
    """Cada ruta del servicio debe responder según su propia lógica."""

    def setUp(self):
        self.empresa = Empresa.objects.create(nombre="Agrícola Uno")
        self.user = User.objects.create_user("ops", password="x")
        Perfil.objects.create(
            usuario=self.user, codigo="E", nombre="Ops", empresa=None, rol=Rol.EQUIPO
        )

    def _peticion(self, ruta, cabeceras=None, metodo="GET", cuerpo=None):
        """Llama a la app ASGI unificada y devuelve (estado, cabeceras)."""
        import httpx2

        from sunfastllm.asgi_unificado import construir_app

        app = construir_app()

        async def ejecutar():
            # Starlette necesita el lifespan para arrancar el gestor de
            # sesiones del MCP. Sin él, cualquier ruta /mcp falla.
            async with app.router.lifespan_context(app):
                transporte = httpx2.ASGITransport(app=app)
                async with httpx2.AsyncClient(
                    transport=transporte,
                    base_url="http://testserver",
                    timeout=20,
                    follow_redirects=False,
                ) as c:
                    return await c.request(
                        metodo, ruta, headers=cabeceras or {}, content=cuerpo
                    )

        r = asyncio.run(ejecutar())
        return r.status_code, r.headers

    def test_salud_responde_sin_token(self):
        estado, _ = self._peticion("/salud")
        self.assertEqual(estado, 200)

    def test_mcp_sin_token_da_401(self):
        estado, cabeceras = self._peticion(
            "/mcp",
            cabeceras={"content-type": "application/json"},
            metodo="POST",
            cuerpo=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}),
        )
        self.assertEqual(estado, 401)
        self.assertIn("Bearer", cabeceras.get("www-authenticate", ""))

    def test_la_raiz_no_exige_token_del_mcp(self):
        """Regresion: el middleware del MCP llegaba a interceptar la web."""
        estado, _ = self._peticion("/operacion/")
        self.assertNotEqual(
            estado, 401,
            "La web de Django no debe pedir el token del MCP.",
        )

    def test_admin_no_exige_token_del_mcp(self):
        """Regresion: /admin/ devolvía 401 en vez de redirigir al login."""
        estado, _ = self._peticion("/admin/")
        self.assertNotEqual(estado, 401)
        self.assertEqual(estado, 302, "Debería redirigir al login de Django.")

    def test_ruta_inexistente_da_404(self):
        estado, _ = self._peticion("/no-existe-esta-ruta/")
        self.assertEqual(estado, 404)

    def test_las_rutas_del_mcp_llevan_token(self):
        """El middleware solo actúa sobre /mcp y sus subrutas."""
        from mcp_sunfast.server_http import AutenticacionMiddleware

        protegidas = AutenticacionMiddleware.RUTAS_PROTEGIDAS
        self.assertIn("/mcp", protegidas)
        self.assertNotIn("/", protegidas)
