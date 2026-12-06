"""Registro en el admin de Django."""

from django.contrib import admin

from .models import CostoProveedor, Documento, Empresa, Perfil, Proveedor, Viaje


class DocumentoInline(admin.TabularInline):
    model = Documento
    extra = 0


@admin.register(Empresa)
class EmpresaAdmin(admin.ModelAdmin):
    list_display = ("nombre", "creado_en")
    search_fields = ("nombre",)


@admin.register(Proveedor)
class ProveedorAdmin(admin.ModelAdmin):
    list_display = ("nombre",)
    search_fields = ("nombre",)


@admin.register(Perfil)
class PerfilAdmin(admin.ModelAdmin):
    list_display = ("nombre", "codigo", "rol", "empresa", "usuario")
    list_filter = ("rol", "empresa")
    search_fields = ("nombre", "codigo", "usuario__username")


@admin.register(Viaje)
class ViajeAdmin(admin.ModelAdmin):
    list_display = (
        "folio", "empresa", "estado", "origen", "destino",
        "fecha_carga", "precio_cliente",
    )
    list_filter = ("estado", "equipo", "empresa")
    search_fields = ("folio", "origen", "destino", "producto")
    date_hierarchy = "fecha_carga"
    inlines = [DocumentoInline]
    readonly_fields = ("creado_en", "actualizado_en")
    fieldsets = (
        ("Identificación", {"fields": ("folio", "empresa", "estado")}),
        ("Ruta", {"fields": ("origen", "destino", "equipo", "producto")}),
        ("Fechas", {"fields": ("fecha_carga", "fecha_entrega")}),
        ("Operación", {"fields": ("unidad", "operador", "gps_url", "factura")}),
        ("Comercial", {"fields": ("precio_cliente",)}),
        (
            "Interno (no visible al cliente)",
            {
                "fields": ("proveedor", "costo_proveedor"),
                "classes": ("collapse",),
            },
        ),
        ("Auditoría", {"fields": ("creado_en", "actualizado_en")}),
    )


@admin.register(Documento)
class DocumentoAdmin(admin.ModelAdmin):
    list_display = ("nombre", "viaje", "interno")
    list_filter = ("interno",)
    search_fields = ("nombre", "viaje__folio")


@admin.register(CostoProveedor)
class CostoProveedorAdmin(admin.ModelAdmin):
    list_display = (
        "proveedor", "origen", "destino", "equipo",
        "costo", "fecha", "vigencia_dias", "vigente_hasta",
    )
    list_filter = ("equipo", "proveedor")
    search_fields = ("origen", "destino", "proveedor__nombre")
    date_hierarchy = "fecha"
    # Derivado en save(); que no se pueda editar a mano evita incoherencias.
    readonly_fields = ("vigente_hasta",)
