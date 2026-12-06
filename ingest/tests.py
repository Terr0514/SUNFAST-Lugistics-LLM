"""Pruebas del parser y de la carga de archivos."""

import io

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from .models import Dataset, Record
from .parsers import ParseError, coerce_scalar, parse_csv, parse_json
from .services import load_file


class CoerceScalarTests(TestCase):
    def test_numeros_exactos_se_convierten(self):
        self.assertEqual(coerce_scalar("42"), 42)
        self.assertEqual(coerce_scalar(" -7 "), -7)
        self.assertEqual(coerce_scalar("3.5"), 3.5)

    def test_ceros_a_la_izquierda_se_conservan_como_texto(self):
        # El caso que motiva la comprobación de ida y vuelta.
        self.assertEqual(coerce_scalar("007"), "007")
        self.assertEqual(coerce_scalar("01"), "01")

    def test_booleanos(self):
        self.assertIs(coerce_scalar("true"), True)
        self.assertIs(coerce_scalar("NO"), False)
        self.assertIs(coerce_scalar("sí"), True)

    def test_vacios_son_none(self):
        self.assertIsNone(coerce_scalar(""))
        self.assertIsNone(coerce_scalar("   "))

    def test_texto_normal_no_se_toca(self):
        self.assertEqual(coerce_scalar("hola"), "hola")
        self.assertEqual(coerce_scalar("1,5"), "1,5")
        self.assertEqual(coerce_scalar("1e5"), "1e5")


class ParseCsvTests(TestCase):
    def test_csv_basico(self):
        raw = b"nombre,edad\nAna,30\nLuis,25\n"
        result = parse_csv(raw)
        self.assertEqual(result.columns, ["nombre", "edad"])
        self.assertEqual(result.rows[0], {"nombre": "Ana", "edad": 30})
        self.assertEqual(len(result.rows), 2)

    def test_detecta_punto_y_coma(self):
        raw = "a;b\n1;2\n".encode("utf-8")
        self.assertEqual(parse_csv(raw).columns, ["a", "b"])

    def test_detecta_tabulador(self):
        raw = b"a\tb\n1\t2\n"
        self.assertEqual(parse_csv(raw).columns, ["a", "b"])

    def test_bom_se_elimina(self):
        raw = "nombre\nAna\n".encode("utf-8-sig")
        self.assertEqual(parse_csv(raw).columns, ["nombre"])

    def test_encabezados_duplicados_se_renombran(self):
        raw = b"a,a,a_2\n1,2,3\n"
        self.assertEqual(parse_csv(raw).columns, ["a", "a_2", "a_2_2"])

    def test_celdas_de_mas_se_avisan(self):
        raw = b"a,b\n1,2,3\n"
        result = parse_csv(raw)
        self.assertEqual(len(result.rows), 1)
        self.assertTrue(any("de más" in w for w in result.warnings))

    def test_celdas_de_menos_se_rellenan(self):
        raw = b"a,b,c\n1,2\n"
        self.assertEqual(parse_csv(raw).rows[0], {"a": 1, "b": 2, "c": None})

    def test_filas_vacias_se_ignoran(self):
        raw = b"a\n1\n\n\n2\n"
        self.assertEqual(len(parse_csv(raw).rows), 2)

    def test_solo_encabezados_falla(self):
        with self.assertRaises(ParseError):
            parse_csv(b"a,b\n")

    def test_vacio_falla(self):
        with self.assertRaises(ParseError):
            parse_csv(b"")


class ParseJsonTests(TestCase):
    def test_lista_de_objetos(self):
        raw = b'[{"a": 1, "b": "x"}, {"a": 2, "b": "y"}]'
        result = parse_json(raw)
        self.assertEqual(result.columns, ["a", "b"])
        self.assertEqual(result.rows[1], {"a": 2, "b": "y"})

    def test_objeto_suelto(self):
        result = parse_json(b'{"a": 1}')
        self.assertEqual(len(result.rows), 1)
        self.assertEqual(result.rows[0], {"a": 1})

    def test_sobre_con_data(self):
        raw = b'{"data": [{"a": 1}], "total": 1}'
        self.assertEqual(parse_json(raw).rows[0], {"a": 1})

    def test_claves_distintas_se_unifican(self):
        raw = b'[{"a": 1}, {"b": 2}]'
        result = parse_json(raw)
        self.assertEqual(result.columns, ["a", "b"])
        self.assertEqual(result.rows[0], {"a": 1, "b": None})
        self.assertEqual(result.rows[1], {"a": None, "b": 2})

    def test_lista_de_escalares(self):
        result = parse_json(b"[1, 2, 3]")
        self.assertEqual(result.columns, ["value"])
        self.assertEqual(result.rows[0], {"value": 1})

    def test_json_invalido_da_mensaje_con_linea(self):
        with self.assertRaises(ParseError) as ctx:
            parse_json(b'{"a": }')
        self.assertIn("línea", str(ctx.exception))

    def test_lista_vacia_falla(self):
        with self.assertRaises(ParseError):
            parse_json(b"[]")


class LoadFileTests(TestCase):
    def test_carga_csv_crea_dataset_y_registros(self):
        upload = SimpleUploadedFile("d.csv", b"a,b\n1,2\n3,4\n", "text/csv")
        result = load_file(upload)
        self.assertEqual(result.dataset.row_count, 2)
        self.assertEqual(result.dataset.file_type, "csv")
        self.assertEqual(Record.objects.filter(dataset=result.dataset).count(), 2)

    def test_nombre_personalizado(self):
        upload = SimpleUploadedFile("d.csv", b"a\n1\n", "text/csv")
        result = load_file(upload, name="Mi dataset")
        self.assertEqual(result.dataset.name, "Mi dataset")

    def test_archivo_guardado_no_queda_vacio(self):
        upload = SimpleUploadedFile("d.csv", b"a\n1\n", "text/csv")
        result = load_file(upload)
        self.assertGreater(result.dataset.source_file.size, 0)

    def test_archivo_invalido_no_crea_dataset(self):
        upload = SimpleUploadedFile("d.csv", b"", "text/csv")
        with self.assertRaises(ParseError):
            load_file(upload)
        self.assertEqual(Dataset.objects.count(), 0)

    def test_numeros_de_fila_consecutivos(self):
        upload = SimpleUploadedFile("d.csv", b"a\n1\n2\n3\n", "text/csv")
        result = load_file(upload)
        numbers = list(
            result.dataset.records.values_list("row_number", flat=True)
        )
        self.assertEqual(numbers, [1, 2, 3])

    def test_json_preserva_tipos_anidados(self):
        raw = b'[{"id": 1, "tags": ["x", "y"], "meta": {"k": "v"}}]'
        upload = SimpleUploadedFile("d.json", raw, "application/json")
        result = load_file(upload)
        data = result.dataset.records.first().data
        self.assertEqual(data["tags"], ["x", "y"])
        self.assertEqual(data["meta"], {"k": "v"})


class RequiereSesionTests(TestCase):
    """Sin sesión no se ve nada: es una herramienta interna.

    Regresion: las tres vistas estuvieron sin `@login_required` en producción,
    así que cualquiera podía listar los datasets, subir archivos de hasta
    50 MB y ver cualquier dataset enumerando IDs.
    """

    def test_listado_exige_sesion(self):
        respuesta = self.client.get(reverse("ingest:dataset_list"))
        self.assertEqual(respuesta.status_code, 302)
        self.assertIn("/operacion/entrar/", respuesta["Location"])

    def test_subida_exige_sesion(self):
        upload = SimpleUploadedFile("d.csv", b"a\n1\n", "text/csv")
        respuesta = self.client.post(reverse("ingest:upload"), {"archivo": upload})
        self.assertEqual(respuesta.status_code, 302)
        self.assertEqual(Dataset.objects.count(), 0, "No debe escribir sin sesión.")

    def test_detalle_exige_sesion(self):
        dataset = load_file(
            SimpleUploadedFile("d.csv", b"a\n1\n", "text/csv")
        ).dataset
        respuesta = self.client.get(
            reverse("ingest:dataset_detail", args=[dataset.pk])
        )
        self.assertEqual(respuesta.status_code, 302)


class ViewTests(TestCase):
    def setUp(self):
        self.usuario = User.objects.create_user("ops", password="clave")
        self.client.force_login(self.usuario)

    def test_listado_vacio(self):
        response = self.client.get(reverse("ingest:dataset_list"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Todavía no hay datasets")

    def test_subida_por_formulario(self):
        upload = SimpleUploadedFile("d.csv", b"a,b\n1,2\n", "text/csv")
        response = self.client.post(
            reverse("ingest:upload"), {"archivo": upload}, follow=True
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Dataset.objects.count(), 1)
        self.assertContains(response, "cargado")

    def test_subida_invalida_muestra_error(self):
        upload = SimpleUploadedFile("d.csv", b"", "text/csv")
        response = self.client.post(reverse("ingest:upload"), {"archivo": upload})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Dataset.objects.count(), 0)
        self.assertTrue(response.context["form"].errors)

    def test_detalle_muestra_vista_previa(self):
        upload = SimpleUploadedFile("d.csv", b"a\n1\n", "text/csv")
        dataset = load_file(upload).dataset
        response = self.client.get(
            reverse("ingest:dataset_detail", args=[dataset.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Vista previa")
