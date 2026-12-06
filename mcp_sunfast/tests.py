"""Pruebas del servidor MCP y de la sesión.

Cubren las dos cosas que pueden salir mal de verdad:

1. **Autenticación**: que el token caduque, se revoque al cambiar la
   contraseña, y no se pueda falsificar.
2. **Aislamiento por rol**: que un usuario cliente no alcance los costos ni
   los datos internos por ninguna herramienta.
"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.contrib.auth.models import User
from django.core import signing
from django.test import TestCase, override_settings

from operacion.models import (
    CostoProveedor,
    Documento,
    Empresa,
    Equipo,
    EstadoViaje,
    Perfil,
    Proveedor,
    Rol,
    Viaje,
)

from . import sesion as mod_sesion
from .sesion import (
    ARCHIVO_SESION,
    DURACION,
    SAL,
    SinSesion,
    crear_token,
    iniciar_sesion,
    resolver_token,
)
from .tools import consultas as c


class BaseMCP(TestCase):
    def setUp(self):
        self.uno = Empresa.objects.create(nombre="Agrícola Uno")
        self.dos = Empresa.objects.create(nombre="Empaques Dos")
        self.alfa = Proveedor.objects.create(nombre="Transportes Alfa")

        self.viaje = Viaje.objects.create(
            folio="20418", empresa=self.uno, estado=EstadoViaje.EN_TRANSITO,
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, producto="Material",
            fecha_carga=date(2026, 12, 4), fecha_entrega=date(2026, 12, 7),
            precio_cliente=Decimal("75000"), proveedor=self.alfa,
            costo_proveedor=Decimal("64000"),
        )
        Documento.objects.create(
            viaje=self.viaje, nombre="Carta porte.pdf",
            url="https://x/1.pdf", interno=False,
        )
        Documento.objects.create(
            viaje=self.viaje, nombre="Pago proveedor.pdf",
            url="https://x/pp.pdf", interno=True,
        )

        self.user_equipo = User.objects.create_user("ops", password="clave-ops")
        self.perfil_equipo = Perfil.objects.create(
            usuario=self.user_equipo, codigo="E", nombre="Operaciones",
            empresa=None, rol=Rol.EQUIPO,
        )
        self.user_cliente = User.objects.create_user("ana", password="clave-ana")
        self.perfil_cliente = Perfil.objects.create(
            usuario=self.user_cliente, codigo="C", nombre="Ana",
            empresa=self.uno, rol=Rol.CLIENTE,
        )


class SesionTests(BaseMCP):
    """El token debe caducar, revocarse y no poder falsificarse."""

    def test_token_valido_resuelve_el_usuario(self):
        s = resolver_token(crear_token(self.user_equipo))
        self.assertEqual(s.usuario.pk, self.user_equipo.pk)
        self.assertTrue(s.es_equipo)

    def test_token_falsificado_se_rechaza(self):
        with self.assertRaises(SinSesion):
            resolver_token("esto.no.es.un.token")

    def test_token_alterado_se_rechaza(self):
        token = crear_token(self.user_equipo)
        manipulado = token[:-4] + ("aaaa" if not token.endswith("aaaa") else "bbbb")
        with self.assertRaises(SinSesion):
            resolver_token(manipulado)

    def test_token_de_otra_sal_no_sirve(self):
        """Un token firmado para otro propósito no debe valer aquí."""
        ajeno = signing.TimestampSigner(salt="otra-sal", key="x").sign("{}")
        with self.assertRaises(SinSesion):
            resolver_token(ajeno)

    def test_token_caducado_se_rechaza(self):
        token = crear_token(self.user_equipo)
        # Se simula que ya pasó la duración de la sesión.
        futuro = int(DURACION.total_seconds()) + 60
        with mock.patch("time.time", return_value=__import__("time").time() + futuro):
            with self.assertRaises(SinSesion) as ctx:
                resolver_token(token)
        self.assertIn("caducó", str(ctx.exception))

    def test_cambiar_la_contrasena_revoca_la_sesion(self):
        token = crear_token(self.user_equipo)
        self.user_equipo.set_password("otra-clave-distinta")
        self.user_equipo.save()
        with self.assertRaises(SinSesion) as ctx:
            resolver_token(token)
        self.assertIn("contraseña cambió", str(ctx.exception))

    def test_usuario_desactivado_no_puede_usar_su_token(self):
        token = crear_token(self.user_equipo)
        self.user_equipo.is_active = False
        self.user_equipo.save()
        with self.assertRaises(SinSesion):
            resolver_token(token)

    def test_usuario_borrado_no_puede_usar_su_token(self):
        token = crear_token(self.user_equipo)
        self.user_equipo.delete()
        with self.assertRaises(SinSesion):
            resolver_token(token)

    def test_login_con_contrasena_mala_falla(self):
        with self.assertRaises(SinSesion):
            iniciar_sesion("ops", "incorrecta")

    def test_login_sin_perfil_falla(self):
        User.objects.create_user("solo", password="x")
        with self.assertRaises(SinSesion) as ctx:
            iniciar_sesion("solo", "x")
        self.assertIn("perfil", str(ctx.exception))

    def test_el_token_no_contiene_la_contrasena(self):
        token = crear_token(self.user_equipo)
        self.assertNotIn("clave-ops", token)
        self.assertNotIn("password", token.lower())


class ArchivoSesionTests(BaseMCP):
    """El token se guarda con permisos restrictivos."""

    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.ruta = Path(self.tmp.name) / "sesion.json"

    def tearDown(self):
        self.tmp.cleanup()

    def test_se_guarda_con_permisos_0600(self):
        with mock.patch.object(mod_sesion, "ARCHIVO_SESION", self.ruta):
            mod_sesion.guardar(crear_token(self.user_equipo))
        modo = self.ruta.stat().st_mode & 0o777
        self.assertEqual(modo, 0o600, f"permisos {oct(modo)}, se esperaba 0o600")

    def test_abrir_sin_archivo_falla(self):
        with mock.patch.object(mod_sesion, "ARCHIVO_SESION", self.ruta):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SUNFAST_TOKEN", None)
                with self.assertRaises(SinSesion):
                    mod_sesion.abrir_sesion()

    def test_archivo_corrupto_no_revienta(self):
        self.ruta.write_text("{esto no es json")
        with mock.patch.object(mod_sesion, "ARCHIVO_SESION", self.ruta):
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("SUNFAST_TOKEN", None)
                with self.assertRaises(SinSesion):
                    mod_sesion.abrir_sesion()

    def test_borrar_elimina_el_archivo(self):
        self.ruta.write_text('{"token": "x"}')
        with mock.patch.object(mod_sesion, "ARCHIVO_SESION", self.ruta):
            self.assertTrue(mod_sesion.borrar())
            self.assertFalse(self.ruta.exists())
            self.assertFalse(mod_sesion.borrar())


class AislamientoMCPTests(BaseMCP):
    """Un cliente no debe alcanzar los datos internos por ninguna vía."""

    def setUp(self):
        super().setUp()
        self.sesion_equipo = mod_sesion.Sesion(self.user_equipo, "ahora")
        self.sesion_cliente = mod_sesion.Sesion(self.user_cliente, "ahora")

    def test_cliente_solo_ve_su_empresa(self):
        Viaje.objects.create(
            folio="ajeno", empresa=self.dos, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        r = c.buscar_viajes(self.sesion_cliente)
        self.assertEqual([v["folio"] for v in r["viajes"]], ["20418"])

    def test_equipo_ve_todo(self):
        Viaje.objects.create(
            folio="ajeno", empresa=self.dos, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        r = c.buscar_viajes(self.sesion_equipo)
        self.assertEqual(r["total"], 2)

    def test_cliente_no_recibe_costos_en_la_busqueda(self):
        r = c.buscar_viajes(self.sesion_cliente)
        crudo = json.dumps(r)
        self.assertNotIn("costo_proveedor", crudo)
        self.assertNotIn('"proveedor"', crudo)

    def test_equipo_si_recibe_costos(self):
        r = c.buscar_viajes(self.sesion_equipo)
        self.assertIn("costo_proveedor", r["viajes"][0])

    def test_cliente_no_ve_documentos_internos(self):
        d = c.obtener_viaje(self.sesion_cliente, "20418")
        nombres = [x["nombre"] for x in d["documentos"]]
        self.assertIn("Carta porte.pdf", nombres)
        self.assertNotIn("Pago proveedor.pdf", nombres)

    def test_cliente_no_puede_pedir_viaje_ajeno(self):
        Viaje.objects.create(
            folio="ajeno", empresa=self.dos, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        with self.assertRaises(c.ErrorHerramienta):
            c.obtener_viaje(self.sesion_cliente, "ajeno")

    def test_herramientas_internas_bloqueadas_para_cliente(self):
        for nombre, fn in [
            ("analizar_margenes", lambda: c.analizar_margenes(self.sesion_cliente)),
            ("listar_catalogo", lambda: c.listar_catalogo(self.sesion_cliente)),
            ("rutas_problematicas", lambda: c.rutas_problematicas(self.sesion_cliente)),
        ]:
            with self.subTest(herramienta=nombre):
                with self.assertRaises(c.ErrorHerramienta):
                    fn()

    def test_cliente_no_puede_fijar_costo_al_crear(self):
        with self.assertRaises(c.ErrorHerramienta):
            c.crear_viaje(
                self.sesion_cliente, folio="X1", empresa="Agrícola Uno",
                origen="A", destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-15", precio_cliente=1000,
                proveedor="Transportes Alfa", costo_proveedor=500,
            )

    def test_cliente_no_puede_fijar_costo_al_actualizar(self):
        with self.assertRaises(c.ErrorHerramienta):
            c.actualizar_viaje(self.sesion_cliente, "20418", costo_proveedor=50000)

    def test_cliente_no_puede_crear_para_otra_empresa(self):
        with self.assertRaises(c.ErrorHerramienta):
            c.crear_viaje(
                self.sesion_cliente, folio="X2", empresa="Empaques Dos",
                origen="A", destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-15", precio_cliente=1000,
            )

    def test_cliente_no_puede_actualizar_viaje_ajeno(self):
        Viaje.objects.create(
            folio="ajeno", empresa=self.dos, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        with self.assertRaises(c.ErrorHerramienta):
            c.actualizar_viaje(self.sesion_cliente, "ajeno", operador="X")


class HerramientasEquipoTests(BaseMCP):
    def setUp(self):
        super().setUp()
        self.s = mod_sesion.Sesion(self.user_equipo, "ahora")

    def test_crear_viaje(self):
        r = c.crear_viaje(
            self.s, folio="90001", empresa="Agrícola Uno",
            origen="Culiacán, Sin.", destino="Tijuana, B.C.", equipo="seco",
            producto="Tomate", fecha_carga="2026-12-20", precio_cliente=50000,
            proveedor="Transportes Alfa", costo_proveedor=40000,
        )
        self.assertTrue(r["creado"])
        self.assertEqual(r["viaje"]["folio"], "90001")
        self.assertEqual(r["viaje"]["margen_pct"], "20.0")

    def test_no_se_puede_crear_con_folio_duplicado(self):
        """Regresion: salia un IntegrityError crudo en lugar de un mensaje."""
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.crear_viaje(
                self.s, folio="20418", empresa="Agrícola Uno",
                origen="A", destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-20", precio_cliente=1000,
            )
        self.assertIn("Ya existe", str(ctx.exception))
        self.assertIn("actualizar_viaje", str(ctx.exception))

    def test_costo_sin_proveedor_falla(self):
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.crear_viaje(
                self.s, folio="Z1", empresa="Agrícola Uno", origen="A",
                destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-20", precio_cliente=1000,
                costo_proveedor=500,
            )
        self.assertIn("juntos", str(ctx.exception))

    def test_actualizar_precio(self):
        r = c.actualizar_viaje(self.s, "20418", precio_cliente=90000)
        self.assertEqual(r["campos_modificados"], ["precio_cliente"])
        self.viaje.refresh_from_db()
        self.assertEqual(self.viaje.precio_cliente, Decimal("90000"))

    def test_actualizar_solo_toca_lo_indicado(self):
        c.actualizar_viaje(self.s, "20418", operador="Nuevo Operador")
        self.viaje.refresh_from_db()
        self.assertEqual(self.viaje.operador, "Nuevo Operador")
        self.assertEqual(self.viaje.precio_cliente, Decimal("75000"))

    def test_actualizar_deja_proveedor_y_costo_cuadrados(self):
        """Pasar solo el costo con un viaje que ya tiene proveedor es válido."""
        r = c.actualizar_viaje(self.s, "20418", costo_proveedor=70000)
        self.assertIn("costo_proveedor", r["campos_modificados"])
        self.viaje.refresh_from_db()
        self.assertEqual(self.viaje.costo_proveedor, Decimal("70000"))

    def test_actualizar_campo_desconocido_falla(self):
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.actualizar_viaje(self.s, "20418", chorrada="x")
        self.assertIn("desconocido", str(ctx.exception))

    def test_actualizar_folio_inexistente_falla(self):
        with self.assertRaises(c.ErrorHerramienta):
            c.actualizar_viaje(self.s, "no-existe", operador="X")

    def test_equipo_invalido_falla(self):
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.crear_viaje(
                self.s, folio="Z2", empresa="Agrícola Uno", origen="A",
                destino="B", equipo="volador", producto="P",
                fecha_carga="2026-12-20", precio_cliente=1000,
            )
        self.assertIn("Equipo", str(ctx.exception))

    def test_fecha_invalida_da_mensaje_util(self):
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.crear_viaje(
                self.s, folio="Z3", empresa="Agrícola Uno", origen="A",
                destino="B", equipo="seco", producto="P",
                fecha_carga="32/13/2026", precio_cliente=1000,
            )
        self.assertIn("AAAA-MM-DD", str(ctx.exception))

    def test_entrega_antes_de_carga_falla(self):
        with self.assertRaises(c.ErrorHerramienta):
            c.crear_viaje(
                self.s, folio="Z4", empresa="Agrícola Uno", origen="A",
                destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-20", fecha_entrega="2026-12-01",
                precio_cliente=1000,
            )

    def test_empresa_inexistente_lista_las_disponibles(self):
        with self.assertRaises(c.ErrorHerramienta) as ctx:
            c.crear_viaje(
                self.s, folio="Z5", empresa="No Existe", origen="A",
                destino="B", equipo="seco", producto="P",
                fecha_carga="2026-12-20", precio_cliente=1000,
            )
        self.assertIn("Agrícola Uno", str(ctx.exception))

    def test_precio_con_simbolo_y_comas(self):
        r = c.crear_viaje(
            self.s, folio="Z6", empresa="Agrícola Uno", origen="A",
            destino="B", equipo="seco", producto="P",
            fecha_carga="2026-12-20", precio_cliente="$85,000.00",
        )
        self.assertEqual(r["viaje"]["precio_cliente"], "85000.00")

    def test_analizar_margenes(self):
        Viaje.objects.create(
            folio="bajo", empresa=self.uno, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100000"),
            proveedor=self.alfa, costo_proveedor=Decimal("95000"),
        )
        r = c.analizar_margenes(self.s)
        self.assertEqual([v["folio"] for v in r["por_debajo_del_umbral"]], ["bajo"])

    def test_buscar_por_estado_y_ruta(self):
        self.assertEqual(c.buscar_viajes(self.s, estado="entregado")["total"], 0)
        self.assertEqual(c.buscar_viajes(self.s, origen="Guadalajara")["total"], 1)
        self.assertEqual(c.buscar_viajes(self.s, destino="Ensenada")["total"], 1)


class CatalogoTests(BaseMCP):
    def setUp(self):
        super().setUp()
        self.s = mod_sesion.Sesion(self.user_equipo, "ahora")
        self.vencida = CostoProveedor.objects.create(
            origen="A", destino="B", equipo=Equipo.SECO, proveedor=self.alfa,
            costo=Decimal("1000"), fecha=date(2026, 1, 1), vigencia_dias=10,
        )

    def test_listar_catalogo_marca_vencidas(self):
        r = c.listar_catalogo(self.s)
        self.assertEqual(r["total"], 1)
        self.assertFalse(r["tarifas"][0]["vigente_hoy"])

    def test_vigente_hasta_es_correcto(self):
        r = c.listar_catalogo(self.s)
        self.assertEqual(r["tarifas"][0]["vigente_hasta"], "2026-01-11")
