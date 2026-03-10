from django.urls import path
from . import views

app_name = "offices"

urlpatterns = [

    # =====================================================
    # OFFICE DASHBOARD / LIST
    # =====================================================
    path("", views.dashboard, name="list"),

    # =====================================================
    # CREATE OFFICE
    # =====================================================
    path("create/", views.create_office, name="create"),

    # =====================================================
    # UPDATE OFFICE
    # =====================================================
    path("<int:pk>/edit/", views.edit_office, name="edit"),

    # =====================================================
    # DELETE OFFICE
    # =====================================================
    path("<int:pk>/delete/", views.delete_office, name="delete"),

]
