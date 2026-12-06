"""Pruebas del dominio: márgenes, vigencias y aislamiento de datos internos."""

from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.utils import IntegrityError
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from .models import (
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
from .services import (
    DIFIERE,
    EXACTO,
    MAS_BARATA_DISPONIBLE,
    SIN_COSTO,
    SIN_RUTA_EN_CATALOGO,
    SIN_TARIFA_VIGENTE,
    analizar_viaje,
    resumen_margenes,
    rutas_sin_tarifa,
    tarifas_vencidas,
)


class BaseFixture(TestCase):
    """Datos mínimos compartidos: dos empresas, dos proveedores."""

    def setUp(self):
        self.uno = Empresa.objects.create(nombre="Agrícola Uno")
        self.dos = Empresa.objects.create(nombre="Empaques Dos")
        self.alfa = Proveedor.objects.create(nombre="Transportes Alfa")
        self.beta = Proveedor.objects.create(nombre="Fletes Beta")

    def crear_viaje(self, folio="100", **kwargs):
        valores = {
            "empresa": self.uno,
            "estado": EstadoViaje.EN_TRANSITO,
            "origen": "Guadalajara, Jal.",
            "destino": "Ensenada, B.C.",
            "equipo": Equipo.SECO,
            "producto": "Material",
            "fecha_carga": date(2026, 11, 20),
            "precio_cliente": Decimal("75000"),
            "proveedor": self.alfa,
            "costo_proveedor": Decimal("64000"),
        }
        valores.update(kwargs)
        return Viaje.objects.create(folio=folio, **valores)


class MargenTests(BaseFixture):
    def test_margen_calculado(self):
        v = self.crear_viaje()
        self.assertEqual(v.utilidad, Decimal("11000"))
        self.assertAlmostEqual(float(v.margen), 0.1467, places=4)
        # margen_pct es el que usan las plantillas: 14.67, no 0.1467.
        self.assertEqual(v.margen_pct, Decimal("14.7"))

    def test_margen_pct_en_el_html(self):
        """Regresion: la plantilla mostraba 0.14% por un filtro de texto."""
        self.crear_viaje()
        user = User.objects.create_user("vista", password="x")
        Perfil.objects.create(
            usuario=user, codigo="V", nombre="V", empresa=self.uno, rol=Rol.EQUIPO,
        )
        self.client.force_login(user)
        html = self.client.get(reverse("operacion:listado")).content.decode()
        self.assertIn("14.7%", html)
        self.assertNotIn("0.14%", html)

    def test_margen_none_sin_costo(self):
        v = self.crear_viaje(proveedor=None, costo_proveedor=None)
        self.assertIsNone(v.margen)
        self.assertIsNone(v.utilidad)
        self.assertFalse(v.bajo_margen)

    def test_bajo_margen_respeta_el_umbral(self):
        # 75000 - 67000 = 8000 -> 10.67%, por debajo del 12%.
        v = self.crear_viaje(costo_proveedor=Decimal("67000"))
        self.assertTrue(v.bajo_margen)

    def test_margen_justo_en_el_umbral_no_alerta(self):
        # 75000 * 0.12 = 9000, asi que el costo limite es 66000 -> 12.00%.
        v = self.crear_viaje(costo_proveedor=Decimal("66000"))
        self.assertAlmostEqual(float(v.margen), 0.12, places=6)
        self.assertFalse(v.bajo_margen)

    def test_resumen_margenes(self):
        self.crear_viaje(folio="1", costo_proveedor=Decimal("64000"))
        self.crear_viaje(folio="2", costo_proveedor=Decimal("70000"))
        self.crear_viaje(folio="3", proveedor=None, costo_proveedor=None)

        r = resumen_margenes()
        self.assertEqual(r.total_viajes, 3)
        self.assertEqual(r.con_costo, 2)
        self.assertEqual([v.folio for v in r.por_debajo], ["2"])
        self.assertEqual([v.folio for v in r.sin_costo], ["3"])
        self.assertEqual(r.utilidad_total, Decimal("16000"))


class CostoProveedorTests(BaseFixture):
    def test_vigente_hasta_se_calcula_al_guardar(self):
        c = CostoProveedor.objects.create(
            origen="A", destino="B", equipo=Equipo.SECO,
            proveedor=self.alfa, costo=Decimal("1000"),
            fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        self.assertEqual(c.vigente_hasta, date(2026, 12, 1))

    def test_vigencia_es_intervalo_semiabierto(self):
        c = CostoProveedor.objects.create(
            origen="A", destino="B", equipo=Equipo.SECO,
            proveedor=self.alfa, costo=Decimal("1000"),
            fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        self.assertTrue(c.vigente_en(date(2026, 11, 1)))    # primer dia
        self.assertTrue(c.vigente_en(date(2026, 11, 30)))   # ultimo dia
        self.assertFalse(c.vigente_en(date(2026, 12, 1)))   # ya vencida

    def test_vigentes_en_consulta(self):
        CostoProveedor.objects.create(
            origen="A", destino="B", equipo=Equipo.SECO,
            proveedor=self.alfa, costo=Decimal("1000"),
            fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        self.assertEqual(
            CostoProveedor.vigentes_en(date(2026, 11, 15), "A", "B", Equipo.SECO).count(),
            1,
        )
        self.assertEqual(
            CostoProveedor.vigentes_en(date(2026, 12, 15), "A", "B", Equipo.SECO).count(),
            0,
        )

    def test_mejor_precio_elige_la_mas_barata(self):
        for prov, costo in [(self.alfa, 1000), (self.beta, 800)]:
            CostoProveedor.objects.create(
                origen="A", destino="B", equipo=Equipo.SECO,
                proveedor=prov, costo=Decimal(costo),
                fecha=date(2026, 11, 1), vigencia_dias=30,
            )
        mejor = CostoProveedor.mejor_precio_para_ruta(date(2026, 11, 15), "A", "B", Equipo.SECO)
        self.assertEqual(mejor.costo, Decimal("800"))

    def test_vigencia_debe_ser_positiva(self):
        c = CostoProveedor(
            origen="A", destino="B", equipo=Equipo.SECO,
            proveedor=self.alfa, costo=Decimal("1"),
            fecha=date(2026, 11, 1), vigencia_dias=0,
        )
        with self.assertRaises(IntegrityError):
            c.save()


class AnalizarViajeTests(BaseFixture):
    def _tarifa(self, costo="64000", fecha=date(2026, 11, 1)):
        return CostoProveedor.objects.create(
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, proveedor=self.alfa,
            costo=Decimal(costo), fecha=fecha, vigencia_dias=30,
        )

    def test_costo_exacto(self):
        self._tarifa("64000")
        tipos = {d.tipo for d in analizar_viaje(self.crear_viaje())}
        self.assertIn(EXACTO, tipos)

    def test_costo_difiere_reporta_la_brecha(self):
        self._tarifa("60000")
        d = [x for x in analizar_viaje(self.crear_viaje()) if x.tipo == DIFIERE]
        self.assertTrue(d)
        self.assertEqual(d[0].diferencia, Decimal("4000"))

    def test_sin_tarifa_vigente(self):
        # La tarifa existe pero rige despues de la fecha de carga.
        self._tarifa(fecha=date(2026, 12, 1))
        tipos = {d.tipo for d in analizar_viaje(self.crear_viaje())}
        self.assertIn(SIN_TARIFA_VIGENTE, tipos)

    def test_ruta_fuera_de_catalogo(self):
        tipos = {d.tipo for d in analizar_viaje(self.crear_viaje())}
        self.assertIn(SIN_RUTA_EN_CATALOGO, tipos)

    def test_sin_costo(self):
        v = self.crear_viaje(proveedor=None, costo_proveedor=None)
        tipos = {d.tipo for d in analizar_viaje(v)}
        self.assertIn(SIN_COSTO, tipos)

    def test_sugiere_alternativa_mas_barata(self):
        self._tarifa("64000")
        CostoProveedor.objects.create(
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, proveedor=self.beta,
            costo=Decimal("50000"), fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        hallazgos = analizar_viaje(self.crear_viaje())
        mensajes = " ".join(d.mensaje for d in hallazgos)
        self.assertIn("más barata", mensajes)
        self.assertIn("Fletes Beta", mensajes)
        # El costo cuadra con Alfa, pero ademas se avisa de la opcion barata.
        self.assertIn(MAS_BARATA_DISPONIBLE, {d.tipo for d in hallazgos})

    def test_costo_exacto_y_mas_barata_a_la_vez(self):
        """Regresion: el return temprano ocultaba la sugerencia de ahorro."""
        self._tarifa("64000")
        CostoProveedor.objects.create(
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, proveedor=self.beta,
            costo=Decimal("50000"), fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        tipos = {d.tipo for d in analizar_viaje(self.crear_viaje())}
        self.assertEqual(tipos, {EXACTO, MAS_BARATA_DISPONIBLE})

    def test_sin_alerta_cuando_ya_es_la_mas_barata(self):
        self._tarifa("64000")
        CostoProveedor.objects.create(
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, proveedor=self.beta,
            costo=Decimal("90000"), fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        tipos = {d.tipo for d in analizar_viaje(self.crear_viaje())}
        self.assertEqual(tipos, {EXACTO})


class AnalisisGlobalTests(BaseFixture):
    def test_rutas_sin_tarifa(self):
        self.crear_viaje(folio="1")
        CostoProveedor.objects.create(
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, proveedor=self.alfa,
            costo=Decimal("1"), fecha=date(2026, 11, 1), vigencia_dias=30,
        )
        self.assertEqual(rutas_sin_tarifa(), [])

    def test_tarifas_vencidas(self):
        CostoProveedor.objects.create(
            origen="A", destino="B", equipo=Equipo.SECO, proveedor=self.alfa,
            costo=Decimal("1"), fecha=date(2026, 1, 1), vigencia_dias=10,
        )
        vencidas = tarifas_vencidas(date(2026, 12, 5))
        self.assertEqual(len(vencidas), 1)


class AislamientoDatosInternosTests(BaseFixture):
    """El punto de seguridad central: un cliente no debe ver los costos."""

    def setUp(self):
        super().setUp()
        self.viaje = self.crear_viaje(folio="500")

        self.user_cliente = User.objects.create_user("ana", password="x")
        Perfil.objects.create(
            usuario=self.user_cliente, codigo="C1", nombre="Ana",
            empresa=self.uno, rol=Rol.CLIENTE,
        )
        self.user_equipo = User.objects.create_user("ops", password="x")
        Perfil.objects.create(
            usuario=self.user_equipo, codigo="E1", nombre="Ops",
            empresa=None, rol=Rol.EQUIPO,
        )

    def test_cliente_solo_ve_su_empresa(self):
        self.crear_viaje(folio="501", empresa=self.dos)
        folios = {v.folio for v in Viaje.objects.visible_para(self.user_cliente)}
        self.assertEqual(folios, {"500"})

    def test_equipo_ve_todo(self):
        ajeno = self.crear_viaje(folio="501", empresa=self.dos)
        visibles = Viaje.objects.visible_para(self.user_equipo)
        self.assertIn(self.viaje, visibles)
        self.assertIn(ajeno, visibles)

    def test_anonimo_no_ve_nada(self):
        from django.contrib.auth.models import AnonymousUser
        self.assertEqual(
            list(Viaje.objects.visible_para(AnonymousUser())), []
        )

    def test_cliente_recibe_objetos_publicos(self):
        from .models import ViajePublico
        v = Viaje.objects.visible_para(self.user_cliente)[0]
        self.assertIsInstance(v, ViajePublico)

    def test_equipo_recibe_el_modelo_completo(self):
        v = Viaje.objects.visible_para(self.user_equipo).get(folio="500")
        self.assertIsInstance(v, Viaje)

    def test_costo_no_es_alcanzable_para_el_cliente(self):
        """La barrera real: el atributo no existe, no está simplemente vacío."""
        v = Viaje.objects.visible_para(self.user_cliente)[0]
        self.assertFalse(hasattr(v, "costo_proveedor"))
        self.assertFalse(hasattr(v, "proveedor"))
        self.assertFalse(hasattr(v, "proveedor_id"))

    def test_margen_no_se_filtra_al_cliente(self):
        """El margen se deriva del costo: para un cliente debe ser None."""
        v = Viaje.objects.visible_para(self.user_cliente)[0]
        self.assertIsNone(v.margen)
        self.assertIsNone(v.utilidad)
        self.assertFalse(v.bajo_margen)

    def test_la_consulta_del_cliente_no_selecciona_el_costo(self):
        """A nivel de SQL: la columna del costo no debe aparecer."""
        with CaptureQueriesContext(connection) as ctx:
            list(Viaje.objects.visible_para(self.user_cliente))
        sql = ctx.captured_queries[0]["sql"]
        self.assertNotIn("costo_proveedor", sql)
        self.assertNotIn("proveedor_id", sql)

    def test_cliente_no_tiene_acceso_al_perfil_de_otra_empresa(self):
        Perfil.objects.create(
            usuario=User.objects.create_user("beto", password="x"),
            codigo="C2", nombre="Beto", empresa=self.dos, rol=Rol.CLIENTE,
        )
        ajenos = [
            v
            for v in Viaje.objects.visible_para(self.user_cliente)
            if v.empresa_id == self.dos.pk
        ]
        self.assertEqual(ajenos, [])

    def test_documentos_internos_ocultos_al_cliente(self):
        Documento.objects.create(
            viaje=self.viaje, nombre="Carta porte.pdf",
            url="https://x/1.pdf", interno=False,
        )
        Documento.objects.create(
            viaje=self.viaje, nombre="Pago proveedor.pdf",
            url="https://x/2.pdf", interno=True,
        )
        visibles = Documento.visibles_para(self.user_cliente)
        nombres = set(visibles.values_list("nombre", flat=True))
        self.assertEqual(nombres, {"Carta porte.pdf"})

    def test_equipo_ve_documentos_internos(self):
        Documento.objects.create(
            viaje=self.viaje, nombre="Pago proveedor.pdf",
            url="https://x/2.pdf", interno=True,
        )
        self.assertEqual(Documento.visibles_para(self.user_equipo).count(), 1)

    def test_cliente_sin_empresa_es_invalido(self):
        perfil = Perfil(
            usuario=User.objects.create_user("z", password="x"),
            codigo="Z", nombre="Z", empresa=None, rol=Rol.CLIENTE,
        )
        with self.assertRaises(ValidationError):
            perfil.full_clean()


class RestriccionesTests(BaseFixture):
    def test_no_se_puede_declarar_solo_el_costo(self):
        with self.assertRaises(IntegrityError):
            Viaje.objects.create(
                folio="x", empresa=self.uno, estado=EstadoViaje.ENTREGADO,
                origen="A", destino="B", equipo=Equipo.SECO, producto="P",
                fecha_carga=date(2026, 11, 1), precio_cliente=Decimal("1"),
                proveedor=None, costo_proveedor=Decimal("500"),
            )

    def test_entrega_anterior_a_carga_falla(self):
        with self.assertRaises(IntegrityError):
            self.crear_viaje(
                fecha_carga=date(2026, 11, 10),
                fecha_entrega=date(2026, 11, 1),
            )

    def test_precio_negativo_falla(self):
        with self.assertRaises(IntegrityError):
            self.crear_viaje(precio_cliente=Decimal("-1"))

    def test_folio_unico(self):
        self.crear_viaje(folio="dup")
        with self.assertRaises(IntegrityError):
            self.crear_viaje(folio="dup")

    def test_documento_repetido_en_el_mismo_viaje_falla(self):
        v = self.crear_viaje()
        Documento.objects.create(viaje=v, nombre="d.pdf", url="https://x/d.pdf")
        with self.assertRaises(IntegrityError):
            Documento.objects.create(viaje=v, nombre="d.pdf", url="https://x/otro.pdf")
