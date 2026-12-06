"""Registro en el admin de Django."""

from django.contrib import admin

from .models import Dataset, Record


class RecordInline(admin.TabularInline):
    model = Record
    extra = 0
    fields = ("row_number", "data")
    readonly_fields = ("row_number",)
    show_change_link = False
    max_num = 0
    can_delete = False


@admin.register(Dataset)
class DatasetAdmin(admin.ModelAdmin):
    list_display = ("name", "file_type", "status", "row_count", "created_at")
    list_filter = ("file_type", "status", "created_at")
    search_fields = ("name",)
    readonly_fields = ("row_count", "columns", "created_at", "error_message")
    inlines = [RecordInline]
    date_hierarchy = "created_at"

    def has_add_permission(self, request):
        # Los datasets se crean subiendo un archivo, no a mano.
        return False


@admin.register(Record)
class RecordAdmin(admin.ModelAdmin):
    list_display = ("dataset", "row_number")
    list_filter = ("dataset",)
    search_fields = ("dataset__name",)
