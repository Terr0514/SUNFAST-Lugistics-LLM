"""Rutas de la app ingest."""

from django.urls import path

from . import views

app_name = "ingest"

urlpatterns = [
    path("", views.dataset_list, name="dataset_list"),
    path("subir/", views.upload, name="upload"),
    path("<int:pk>/", views.dataset_detail, name="dataset_detail"),
]
