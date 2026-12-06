"""Rutas de la app operación."""

from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

app_name = "operacion"

urlpatterns = [
    path("", views.listado, name="listado"),
    path(
        "entrar/",
        auth_views.LoginView.as_view(
            template_name="operacion/login.html", redirect_authenticated_user=True
        ),
        name="login",
    ),
    path("salir/", auth_views.LogoutView.as_view(), name="logout"),
    path("importar/", views.importar, name="importar"),
    path("importar/confirmar/", views.confirmar_importacion, name="confirmar_importacion"),
    path("importar/cancelar/", views.cancelar_importacion, name="cancelar_importacion"),
    path("descargar/<str:formato>/", views.descargar, name="descargar"),
    path("viaje/<str:folio>/", views.detalle, name="detalle"),
]
