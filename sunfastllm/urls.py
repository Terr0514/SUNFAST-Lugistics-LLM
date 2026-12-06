"""Enrutado raíz del proyecto."""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path("admin/", admin.site.urls),
    path("operacion/", include("operacion.urls")),
    path("ingest/", include("ingest.urls")),
]

# En desarrollo, sirve los archivos subidos desde MEDIA_ROOT.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
