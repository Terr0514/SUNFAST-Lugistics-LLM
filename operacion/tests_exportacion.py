"""Pruebas del ciclo exportar → editar → reimportar."""

import csv
import io
import json
from datetime import date
from decimal import Decimal

from django.contrib.auth.models import User
from django.test import TestCase
from django.urls import reverse

from .exportacion import (
    COLUMNA_ACCION,
    exportar_documentos_csv,
    exportar_json,
    exportar_viajes_csv,
)
from .importacion import ErrorImportacion, analizar, aplicar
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


class BaseCiclo(TestCase):
    def setUp(self):
        self.uno = Empresa.objects.create(nombre="Agrícola Uno")
        self.dos = Empresa.objects.create(nombre="Empaques Dos")
        self.alfa = Proveedor.objects.create(nombre="Transportes Alfa")

        self.v1 = Viaje.objects.create(
            folio="20418", empresa=self.uno, estado=EstadoViaje.EN_TRANSITO,
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, producto="Material de empaque",
            fecha_carga=date(2026, 12, 4), fecha_entrega=date(2026, 12, 7),
            unidad="T-114", operador="J. Pérez",
            gps_url="https://gps.example/t/20418",
            precio_cliente=Decimal("75000.00"),
            proveedor=self.alfa, costo_proveedor=Decimal("64000.00"),
        )
        Documento.objects.create(
            viaje=self.v1, nombre="01 Orden.pdf",
            url="https://x/1.pdf", interno=False,
        )
        Documento.objects.create(
            viaje=self.v1, nombre="Pago proveedor.pdf",
            url="https://x/pp.pdf", interno=True,
        )

        self.user_equipo = User.objects.create_user("ops", password="x")
        Perfil.objects.create(
            usuario=self.user_equipo, codigo="E", nombre="Ops",
            empresa=None, rol=Rol.EQUIPO,
        )
        self.user_cliente = User.objects.create_user("ana", password="x")
        Perfil.objects.create(
            usuario=self.user_cliente, codigo="C", nombre="Ana",
            empresa=self.uno, rol=Rol.CLIENTE,
        )


class ExportacionJsonTests(BaseCiclo):
    def test_json_incluye_documentos_anidados(self):
        datos = json.loads(exportar_json(self.user_equipo))
        self.assertEqual(datos["version"], 1)
        viaje = datos["viajes"][0]
        nombres = [d["nombre"] for d in viaje["documentos"]]
        self.assertIn("01 Orden.pdf", nombres)
        self.assertIn("Pago proveedor.pdf", nombres)

    def test_json_lleva_columna_accion_vacia(self):
        datos = json.loads(exportar_json(self.user_equipo))
        self.assertEqual(datos["viajes"][0][COLUMNA_ACCION], "")

    def test_fechas_en_iso(self):
        datos = json.loads(exportar_json(self.user_equipo))
        self.assertEqual(datos["viajes"][0]["fecha_carga"], "2026-12-04")

    def test_campos_vacios_se_omiten(self):
        Viaje.objects.create(
            folio="x1", empresa=self.uno, estado=EstadoViaje.POR_CONFIRMAR,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        datos = json.loads(exportar_json(self.user_equipo))
        fila = [v for v in datos["viajes"] if v["folio"] == "x1"][0]
        self.assertNotIn("unidad", fila)
        self.assertNotIn("fecha_entrega", fila)

    def test_cliente_no_recibe_costos(self):
        datos = json.loads(exportar_json(self.user_cliente))
        crudo = json.dumps(datos)
        self.assertNotIn("costo_proveedor", crudo)
        self.assertNotIn("proveedor", crudo)

    def test_cliente_no_recibe_documentos_internos(self):
        datos = json.loads(exportar_json(self.user_cliente))
        nombres = [d["nombre"] for v in datos["viajes"] for d in v.get("documentos", [])]
        self.assertIn("01 Orden.pdf", nombres)
        self.assertNotIn("Pago proveedor.pdf", nombres)

    def test_cliente_solo_ve_su_empresa(self):
        Viaje.objects.create(
            folio="ajeno", empresa=self.dos, estado=EstadoViaje.ENTREGADO,
            origen="A", destino="B", equipo=Equipo.SECO, producto="P",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        datos = json.loads(exportar_json(self.user_cliente))
        folios = [v["folio"] for v in datos["viajes"]]
        self.assertNotIn("ajeno", folios)


class ExportacionCsvTests(BaseCiclo):
    def test_csv_tiene_todas_las_columnas(self):
        texto = exportar_viajes_csv(self.user_equipo)
        fila = next(csv.DictReader(io.StringIO(texto)))
        self.assertEqual(fila["folio"], "20418")
        self.assertEqual(fila["proveedor"], "Transportes Alfa")
        self.assertEqual(fila["costo_proveedor"], "64000.00")
        self.assertIn(COLUMNA_ACCION, fila)

    def test_csv_del_cliente_no_tiene_columnas_internas(self):
        texto = exportar_viajes_csv(self.user_cliente)
        encabezados = next(csv.reader(io.StringIO(texto)))
        self.assertNotIn("proveedor", encabezados)
        self.assertNotIn("costo_proveedor", encabezados)

    def test_comas_dentro_de_comillas(self):
        Viaje.objects.create(
            folio="c1", empresa=self.uno, estado=EstadoViaje.ENTREGADO,
            origen="Guadalajara, Jal.", destino="Ensenada, B.C.",
            equipo=Equipo.SECO, producto="Fresas, congeladas",
            fecha_carga=date(2026, 12, 1), precio_cliente=Decimal("100"),
        )
        texto = exportar_viajes_csv(self.user_equipo)
        filas = {f["folio"]: f for f in csv.DictReader(io.StringIO(texto))}
        self.assertEqual(filas["c1"]["producto"], "Fresas, congeladas")

    def test_documentos_en_csv_aparte(self):
        texto = exportar_documentos_csv(self.user_equipo)
        filas = list(csv.DictReader(io.StringIO(texto)))
        self.assertEqual(len(filas), 2)
        self.assertEqual({f["folio"] for f in filas}, {"20418"})
        internos = [f for f in filas if f["interno"] == "true"]
        self.assertEqual(len(internos), 1)

    def test_documentos_csv_del_cliente_sin_internos(self):
        texto = exportar_documentos_csv(self.user_cliente)
        filas = list(csv.DictReader(io.StringIO(texto)))
        self.assertEqual(len(filas), 1)
        self.assertEqual(filas[0]["nombre"], "01 Orden.pdf")


class RoundTripTests(BaseCiclo):
    """El ciclo completo: exportar, reimportar, comprobar que no cambia nada."""

    def test_json_ida_y_vuelta_es_idempotente(self):
        antes = Viaje.objects.count()
        contenido = exportar_json(self.user_equipo)
        analisis = analizar(contenido, "viajes.json")
        aplicar(analisis, contenido, "viajes.json")
        self.assertEqual(Viaje.objects.count(), antes)
        self.assertEqual(analisis.por_tipo("crear"), [])

    def test_csv_ida_y_vuelta_es_idempotente(self):
        antes = Viaje.objects.count()
        contenido = exportar_viajes_csv(self.user_equipo)
        analisis = analizar(contenido, "viajes.csv")
        aplicar(analisis, contenido, "viajes.csv")
        self.assertEqual(Viaje.objects.count(), antes)
        self.assertEqual(analisis.por_tipo("crear"), [])
        self.assertEqual(analisis.por_tipo("actualizar"), [])

    def test_detecta_cambio_de_precio(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["precio_cliente"] = "80000.00"
        contenido = json.dumps(datos)

        analisis = analizar(contenido, "viajes.json")
        cambios = analisis.por_tipo("actualizar")
        self.assertEqual(len(cambios), 1)
        self.assertIn("precio_cliente", cambios[0].campos)

        aplicar(analisis, contenido, "viajes.json")
        self.v1.refresh_from_db()
        self.assertEqual(self.v1.precio_cliente, Decimal("80000.00"))

    def test_detecta_viaje_nuevo(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"].append({
            "folio": "99999", "empresa": "Agrícola Uno", "estado": "por_confirmar",
            "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
            "fecha_carga": "2026-12-01", "precio_cliente": "1000",
        })
        contenido = json.dumps(datos)

        analisis = analizar(contenido, "viajes.json")
        self.assertEqual(len(analisis.por_tipo("crear")), 1)
        aplicar(analisis, contenido, "viajes.json")
        self.assertTrue(Viaje.objects.filter(folio="99999").exists())

    def test_borrar_con_columna_accion(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0][COLUMNA_ACCION] = "borrar"
        contenido = json.dumps(datos)

        analisis = analizar(contenido, "viajes.json")
        self.assertEqual(len(analisis.por_tipo("borrar")), 1)
        aplicar(analisis, contenido, "viajes.json")
        self.assertFalse(Viaje.objects.filter(folio="20418").exists())

    def test_sin_columna_accion_no_borra_nada(self):
        """La ausencia de la columna no debe interpretarse como borrado."""
        datos = json.loads(exportar_json(self.user_equipo))
        del datos["viajes"][0][COLUMNA_ACCION]
        contenido = json.dumps(datos)

        analisis = analizar(contenido, "viajes.json")
        self.assertEqual(analisis.por_tipo("borrar"), [])
        aplicar(analisis, contenido, "viajes.json")
        self.assertTrue(Viaje.objects.filter(folio="20418").exists())

    def test_borrar_folio_inexistente_solo_avisa(self):
        contenido = json.dumps({
            "viajes": [{"folio": "no-existe", COLUMNA_ACCION: "borrar"}]
        })
        analisis = analizar(contenido, "v.json")
        self.assertEqual(analisis.por_tipo("borrar"), [])
        self.assertTrue(analisis.avisos)


class RobustezTests(BaseCiclo):
    """Lo que Excel y los usuarios suelen romper."""

    def test_folio_numerico_no_duplica(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": 20418, "empresa": "Agrícola Uno", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "2026-12-04", "precio_cliente": "75000",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertEqual(analisis.por_tipo("crear"), [])
        self.assertEqual(len(analisis.por_tipo("actualizar")), 1)

    def test_folio_con_punto_flotante_no_duplica(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "20418.0", "empresa": "Agrícola Uno", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "2026-12-04", "precio_cliente": "75000",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertEqual(analisis.por_tipo("crear"), [])

    def test_fecha_en_formato_espanol(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "20418", "empresa": "Agrícola Uno", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "04/12/2026", "precio_cliente": "75000",
                "proveedor": "Transportes Alfa", "costo_proveedor": "64000",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertEqual(analisis.por_tipo("error"), [])

    def test_fecha_imposible_da_error_legible(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "1", "empresa": "E", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "no es una fecha", "precio_cliente": "1",
            }]
        })
        analisis = analizar(contenido, "v.json")
        errores = analisis.por_tipo("error")
        self.assertEqual(len(errores), 1)
        self.assertIn("Fecha inválida", errores[0].mensaje)

    def test_precio_con_simbolo_y_comas(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "20418", "empresa": "Agrícola Uno", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "2026-12-04", "precio_cliente": "$80,000.00",
                "proveedor": "Transportes Alfa", "costo_proveedor": "64,000.00",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertEqual(analisis.por_tipo("error"), [])

    def test_equipo_invalido_da_error(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "20418", "empresa": "E", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "volador",
                "producto": "P", "fecha_carga": "2026-12-04",
                "precio_cliente": "1",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertIn("Equipo inválido", analisis.por_tipo("error")[0].mensaje)

    def test_proveedor_sin_costo_da_error(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "20418", "empresa": "E", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "seco", "producto": "P",
                "fecha_carga": "2026-12-04", "precio_cliente": "1",
                "proveedor": "Alfa",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertIn("van juntos", analisis.por_tipo("error")[0].mensaje)

    def test_json_invalido_no_revienta(self):
        with self.assertRaises(ErrorImportacion):
            analizar("{esto no es json", "v.json")

    def test_csv_sin_columna_folio_falla(self):
        with self.assertRaises(ErrorImportacion):
            analizar("nombre,otra\nAna,1\n", "v.csv")

    def test_analisis_con_error_no_aplica_nada(self):
        contenido = json.dumps({
            "viajes": [{
                "folio": "nuevo", "empresa": "E", "estado": "entregado",
                "origen": "A", "destino": "B", "equipo": "malo", "producto": "P",
                "fecha_carga": "2026-12-04", "precio_cliente": "1",
            }]
        })
        analisis = analizar(contenido, "v.json")
        self.assertFalse(analisis.aplicable)
        with self.assertRaises(ErrorImportacion):
            aplicar(analisis, contenido, "v.json")
        self.assertFalse(Viaje.objects.filter(folio="nuevo").exists())

    def test_documentos_nuevos_se_crean(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["documentos"].append({
            "nombre": "Nuevo doc.pdf", "url": "https://x/n.pdf", "interno": False,
        })
        contenido = json.dumps(datos)
        aplicar(analizar(contenido, "v.json"), contenido, "v.json")
        self.assertTrue(
            Documento.objects.filter(viaje=self.v1, nombre="Nuevo doc.pdf").exists()
        )

    def test_documentos_ausentes_no_se_borran(self):
        """Quitar un documento del archivo no lo elimina de la base."""
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["documentos"] = []
        contenido = json.dumps(datos)
        aplicar(analizar(contenido, "v.json"), contenido, "v.json")
        self.assertEqual(Documento.objects.filter(viaje=self.v1).count(), 2)


class VistaImportarTests(BaseCiclo):
    def setUp(self):
        super().setUp()
        self.client.force_login(self.user_equipo)

    def _subir(self, contenido, nombre="viajes.json"):
        from django.core.files.uploadedfile import SimpleUploadedFile
        return self.client.post(
            reverse("operacion:importar"),
            {"archivo": SimpleUploadedFile(nombre, contenido.encode("utf-8"))},
        )

    def test_vista_previa_no_escribe_nada(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["precio_cliente"] = "99000.00"
        respuesta = self._subir(json.dumps(datos))
        self.assertEqual(respuesta.status_code, 200)
        self.v1.refresh_from_db()
        self.assertEqual(self.v1.precio_cliente, Decimal("75000.00"))

    def test_confirmar_aplica_los_cambios(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["precio_cliente"] = "99000.00"
        self._subir(json.dumps(datos))
        self.client.post(reverse("operacion:confirmar_importacion"))
        self.v1.refresh_from_db()
        self.assertEqual(self.v1.precio_cliente, Decimal("99000.00"))

    def test_cancelar_no_aplica_nada(self):
        datos = json.loads(exportar_json(self.user_equipo))
        datos["viajes"][0]["precio_cliente"] = "99000.00"
        self._subir(json.dumps(datos))
        self.client.post(reverse("operacion:cancelar_importacion"))
        self.v1.refresh_from_db()
        self.assertEqual(self.v1.precio_cliente, Decimal("75000.00"))

    def test_descarga_json(self):
        respuesta = self.client.get(reverse("operacion:descargar", args=["json"]))
        self.assertEqual(respuesta.status_code, 200)
        self.assertIn("attachment", respuesta["Content-Disposition"])

    def test_descarga_csv_del_cliente_sin_costos(self):
        self.client.force_login(self.user_cliente)
        respuesta = self.client.get(reverse("operacion:descargar", args=["csv"]))
        cuerpo = respuesta.content.decode()
        self.assertNotIn("costo_proveedor", cuerpo)

    def test_sin_perfil_no_accede(self):
        User.objects.create_user("solo", password="x")
        self.client.force_login(User.objects.get(username="solo"))
        respuesta = self.client.get(reverse("operacion:listado"))
        self.assertEqual(respuesta.status_code, 403)


class AutenticacionTests(BaseCiclo):
    """El login es un requisito para que la app sea usable."""

    def test_anonimo_redirige_a_login(self):
        """Regresion: LOGIN_URL sin namespace no resuelve y da error 500."""
        respuesta = self.client.get("/operacion/")
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/operacion/entrar/", respuesta["Location"])

    def test_la_pagina_de_login_carga(self):
        respuesta = self.client.get(reverse("operacion:login"))
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "Contraseña")

    def test_login_real_autentica(self):
        respuesta = self.client.post(
            reverse("operacion:login"),
            {"username": "ops", "password": "x"},
        )
        self.assertEqual(respuesta.status_code, 302)
        respuesta = self.client.get("/operacion/")
        self.assertEqual(respuesta.status_code, 200)

    def test_credenciales_malas_no_entran(self):
        respuesta = self.client.post(
            reverse("operacion:login"),
            {"username": "ops", "password": "incorrecta"},
        )
        self.assertEqual(respuesta.status_code, 200)
        self.assertContains(respuesta, "incorrectos")

    def test_logout_cierra_la_sesion(self):
        self.client.force_login(self.user_equipo)
        self.client.post(reverse("operacion:logout"))
        respuesta = self.client.get("/operacion/")
        self.assertEqual(respuesta.status_code, 302)

    def test_listado_cliente_sin_columna_empresa(self):
        """Regresion: ViajePublico no trae el nombre, salia la celda vacia."""
        self.client.force_login(self.user_cliente)
        html = self.client.get("/operacion/").content.decode()
        self.assertNotIn("<th>Empresa</th>", html)
        self.assertNotIn("<th>Margen</th>", html)

    def test_sin_comentarios_de_plantilla_visibles(self):
        """Regresion: un {# #} multilinea se renderiza como texto en la pagina.

        Django solo reconoce los comentarios de una linea; los que ocupan
        varias se imprimen tal cual. Se comprueba en el HTML servido.
        """
        for usuario in (self.user_equipo, self.user_cliente):
            self.client.force_login(usuario)
            for url in ["/operacion/", "/operacion/importar/", "/operacion/viaje/20418/"]:
                with self.subTest(usuario=usuario.username, url=url):
                    html = self.client.get(url).content.decode()
                    self.assertNotIn("{#", html, f"comentario sin procesar en {url}")
                    self.assertNotIn("#}", html, f"comentario sin procesar en {url}")

    def test_listado_equipo_si_muestra_empresa_y_margen(self):
        self.client.force_login(self.user_equipo)
        html = self.client.get("/operacion/").content.decode()
        self.assertIn("<th>Empresa</th>", html)
        self.assertIn("<th>Margen</th>", html)
        self.assertIn("Agrícola Uno", html)

    def test_todas_las_rutas_privadas_exigen_login(self):
        for url in [
            "/operacion/",
            "/operacion/importar/",
            "/operacion/descargar/json/",
            "/operacion/descargar/csv/",
            "/operacion/viaje/20418/",
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)
