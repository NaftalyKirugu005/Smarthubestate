from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", auth_views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("landlord/", views.landlord_dashboard, name="landlord_dashboard"),
    path("caretaker/", views.caretaker_dashboard, name="caretaker_dashboard"),
    path("tenant/", views.tenant_dashboard, name="tenant_dashboard"),
    
    
        path("landlord/properties/", views.property_list, name="property_list"),
    path("landlord/properties/new/", views.property_create, name="property_create"),
    path("landlord/properties/<int:pk>/", views.property_detail, name="property_detail"),
    path("landlord/tenants/", views.tenant_list, name="tenant_list"),
    path("landlord/tenants/new/", views.tenant_create, name="tenant_create"),
    path("landlord/payments/", views.payment_list, name="payment_list"),
    path("landlord/payments/new/", views.payment_create, name="payment_create"),
    path("maintenance/", views.maintenance_list, name="maintenance_list"),
    path("maintenance/new/", views.maintenance_create, name="maintenance_create"),
    path("maintenance/<int:pk>/", views.maintenance_detail, name="maintenance_detail"),
    path("landlord/caretakers/", views.caretaker_list, name="caretaker_list"),
    path("landlord/caretakers/new/", views.caretaker_create, name="caretaker_create"),
    path("landlord/properties/<int:pk>/edit/", views.property_edit, name="property_edit"),
    path("password/", views.ChangePasswordView.as_view(), name="password_change"),
    path("landlord/tenants/<int:pk>/", views.tenant_detail, name="tenant_detail"),
    path("landlord/tenants/<int:pk>/edit/", views.tenant_edit, name="tenant_edit"),
    path("landlord/leases/<int:pk>/end/", views.lease_end, name="lease_end"),
    path("landlord/units/<int:pk>/edit/", views.unit_edit, name="unit_edit"),
    path("landlord/units/<int:pk>/delete/", views.unit_delete, name="unit_delete"),
    path("landlord/payments/<int:pk>/edit/", views.payment_edit, name="payment_edit"),
    path("landlord/payments/<int:pk>/delete/", views.payment_delete, name="payment_delete"),
    path("landlord/reports/", views.reports, name="reports"),
    path("landlord/reports/payments.csv", views.payments_csv, name="payments_csv"),
    path("landlord/reports/arrears.csv", views.arrears_csv, name="arrears_csv"),
    path("pay/", views.pay_rent, name="pay_rent"),
    path("landlord/payments/<int:pk>/review/", views.payment_review, name="payment_review"),
    path("pay/mpesa/", views.mpesa_pay, name="mpesa_pay"),
    path("pay/callback/<str:token>/", views.mpesa_callback, name="mpesa_callback"),
]