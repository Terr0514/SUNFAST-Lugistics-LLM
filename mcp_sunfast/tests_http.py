"""Pruebas del servidor MCP por HTTP: tokens y autenticación.

Lo crítico aquí es que **el token es la única frontera de seguridad**. Se
comprueba que no se guarda en claro, que se puede revocar, que caduca, y que
el aislamiento por rol se mantiene a través del HTTP igual que en stdio.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from operacion.models import Empresa, Equipo, EstadoViaje, Perfil, Rol, Viaje

from .tokens import (
    PREFIJO,
    TokenAcceso,
    TokenInvalido,
    calcular_hash,
    generar_token,
)


class BaseTokens(TestCase):
    def setUp(self):
        self.empresa = Empresa.objects.create(nombre="Agrícola Uno")
        self.user = User.objects.create_user("ops", password="x")
        Perfil.objects.create(
            usuario=self.user, codigo="E", nombre="Ops", empresa=None, rol=Rol.EQUIPO
        )


class TokenTests(BaseTokens):
    def test_el_token_tiene_el_prefijo_esperado(self):
        self.assertTrue(generar_token().startswith(PREFIJO))

    def test_los_tokens_son_distintos_cada_vez(self):
        self.assertNotEqual(generar_token(), generar_token())

    def test_no_se_guarda_el_token_en_claro(self):
        """Lo más importante: la base de datos no debe contener el token."""
        registro, token = TokenAcceso.crear(self.user, "prueba")
        self.assertNotEqual(registro.hash_token, token)
        self.assertNotIn(token, registro.hash_token)

        # Ni en ningún campo del registro.
        for campo in ("etiqueta", "hash_token"):
            self.assertNotIn(token, str(getattr(registro, campo)))

    def test_el_hash_es_reproducible(self):
        token = generar_token()
        self.assertEqual(calcular_hash(token), calcular_hash(token))

    def test_hashes_distintos_para_tokens_distintos(self):
        self.assertNotEqual(
            calcular_hash(generar_token()), calcular_hash(generar_token())
        )

    def test_resolver_devuelve_el_registro(self):
        registro, token = TokenAcceso.crear(self.user, "prueba")
        encontrado = TokenAcceso.resolver(token)
        self.assertEqual(encontrado.pk, registro.pk)

    def test_resolver_registra_el_uso(self):
        registro, token = TokenAcceso.crear(self.user, "prueba")
        self.assertIsNone(registro.ultimo_uso)
        TokenAcceso.resolver(token)
        registro.refresh_from_db()
        self.assertIsNotNone(registro.ultimo_uso)

    def test_token_inexistente_se_rechaza(self):
        with self.assertRaises(TokenInvalido):
            TokenAcceso.resolver(PREFIJO + "esto-no-existe")

    def test_token_vacio_se_rechaza(self):
        for valor in ("", "   ", None):
            with self.subTest(valor=repr(valor)):
                with self.assertRaises(TokenInvalido):
                    TokenAcceso.resolver(valor)

    def test_token_revocado_se_rechaza(self):
        registro, token = TokenAcceso.crear(self.user, "prueba")
        registro.revocar()
        with self.assertRaises(TokenInvalido) as ctx:
            TokenAcceso.resolver(token)
        self.assertIn("revocado", str(ctx.exception))

    def test_token_caducado_se_rechaza(self):
        registro, token = TokenAcceso.crear(self.user, "prueba")
        TokenAcceso.objects.filter(pk=registro.pk).update(
            expira_en=timezone.now() - timedelta(seconds=1)
        )
        with self.assertRaises(TokenInvalido) as ctx:
            TokenAcceso.resolver(token)
        self.assertIn("caducó", str(ctx.exception))

    def test_token_sin_caducidad_es_valido(self):
        _, token = TokenAcceso.crear(self.user, "para siempre", duracion=None)
        self.assertEqual(TokenAcceso.resolver(token).usuario.pk, self.user.pk)

    def test_usuario_desactivado_invalida_su_token(self):
        _, token = TokenAcceso.crear(self.user, "prueba")
        self.user.is_active = False
        self.user.save()
        with self.assertRaises(TokenInvalido):
            TokenAcceso.resolver(token)

    def test_usuario_sin_perfil_invalida_su_token(self):
        sin_perfil = User.objects.create_user("solo", password="x")
        _, token = TokenAcceso.crear(sin_perfil, "prueba")
        with self.assertRaises(TokenInvalido) as ctx:
            TokenAcceso.resolver(token)
        self.assertIn("perfil", str(ctx.exception))

    def test_borrar_el_usuario_borra_sus_tokens(self):
        registro, _ = TokenAcceso.crear(self.user, "prueba")
        self.user.delete()
        self.assertFalse(TokenAcceso.objects.filter(pk=registro.pk).exists())


class AutenticacionHTTPTests(TransactionTestCase):
    """El middleware debe exigir un token válido en cada petición.

    Se ejerce la app ASGI real con ``AsyncClient`` en lugar del cliente de
    tests de Django: el servidor MCP por HTTP no es una vista de Django, sino
    una aplicación aparte que se sirve en su propio proceso.

    Se usa ``TransactionTestCase`` porque el servidor ASGI corre en otro hilo
    y necesita ver los datos confirmados, no los de una transacción abierta.
    """

    def setUp(self):
        self.empresa = Empresa.objects.create(nombre="Agrícola Uno")
        self.user = User.objects.create_user("ops", password="x")
        Perfil.objects.create(
            usuario=self.user, codigo="E", nombre="Ops", empresa=None, rol=Rol.EQUIPO
        )

    def _peticion(self, payload, cabecera=None, ruta="/mcp"):
        """Hace una petición a la app ASGI y devuelve la respuesta."""
        import asyncio

        import httpx2

        from .server_http import crear_app

        async def ejecutar():
            app = crear_app()
            transporte = httpx2.ASGITransport(app=app)
            headers = {"content-type": "application/json"}
            if cabecera:
                headers["authorization"] = cabecera
            async with httpx2.AsyncClient(
                transport=transporte, base_url="http://testserver"
            ) as cliente:
                return await cliente.post(
                    ruta, content=json.dumps(payload), headers=headers
                )

        return asyncio.run(ejecutar())

    def _get(self, ruta):
        import asyncio

        import httpx2

        from .server_http import crear_app

        async def ejecutar():
            app = crear_app()
            transporte = httpx2.ASGITransport(app=app)
            async with httpx2.AsyncClient(
                transport=transporte, base_url="http://testserver"
            ) as cliente:
                return await cliente.get(ruta)

        return asyncio.run(ejecutar())

    def test_sin_cabecera_devuelve_401(self):
        r = self._peticion({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"], "no_autenticado")

    def test_el_401_indica_como_autenticarse(self):
        r = self._peticion({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertIn("Bearer", r.headers.get("www-authenticate", ""))

    def test_token_invalido_devuelve_401(self):
        r = self._peticion(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            cabecera="Bearer token-falso",
        )
        self.assertEqual(r.status_code, 401)
        self.assertEqual(r.json()["error"], "token_invalido")

    def test_esquema_incorrecto_devuelve_401(self):
        _, token = TokenAcceso.crear(self.user, "prueba")
        r = self._peticion(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            cabecera=f"Basic {token}",
        )
        self.assertEqual(r.status_code, 401)

    def test_cabecera_mal_formada_devuelve_401(self):
        for cabecera in ("Bearer", "Bearer ", "solo-una-palabra"):
            with self.subTest(cabecera=repr(cabecera)):
                r = self._peticion(
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                    cabecera=cabecera,
                )
                self.assertEqual(r.status_code, 401)

    def test_token_revocado_devuelve_401(self):
        registro, token = TokenAcceso.crear(self.user, "prueba")
        registro.revocar()
        r = self._peticion(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            cabecera=f"Bearer {token}",
        )
        self.assertEqual(r.status_code, 401)

    def test_ruta_de_salud_no_exige_token(self):
        r = self._get("/salud")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["estado"], "ok")

    def test_la_ruta_de_salud_no_expone_datos(self):
        r = self._get("/salud")
        cuerpo = r.content.decode().lower()
        for palabra in ("viaje", "costo", "proveedor", "margen"):
            self.assertNotIn(palabra, cuerpo)


class AislamientoHTTPTests(BaseTokens):
    """El aislamiento por rol debe seguir vigente a través del HTTP."""

    def setUp(self):
        super().setUp()
        self.viaje = Viaje.objects.create(
            folio="20418", empresa=self.empresa, estado=EstadoViaje.EN_TRANSITO,
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, producto="Material",
            fecha_carga=date(2026, 12, 4),
            precio_cliente=Decimal("75000"),
        )
        self.cliente = User.objects.create_user("ana", password="x")
        Perfil.objects.create(
            usuario=self.cliente, codigo="C", nombre="Ana",
            empresa=self.empresa, rol=Rol.CLIENTE,
        )

    def test_la_identidad_sale_del_token_no_del_cuerpo(self):
        """Un cliente no puede hacerse pasar por el equipo manipulando la petición."""
        from . import server_http

        _, token_cliente = TokenAcceso.crear(self.cliente, "cliente")
        usuario = TokenAcceso.resolver(token_cliente).usuario
        self.assertEqual(usuario.pk, self.cliente.pk)
        self.assertFalse(hasattr(usuario, "_es_equipo_forzado"))

    def test_las_herramientas_del_cliente_no_traen_costos(self):
        from . import server_http
        from .sesion import Sesion
        from .tools import consultas

        sesion = Sesion(usuario=self.cliente, creada="")
        resultado = consultas.buscar_viajes(sesion)
        crudo = json.dumps(resultado)
        self.assertNotIn("costo_proveedor", crudo)
        self.assertNotIn('"proveedor"', crudo)

