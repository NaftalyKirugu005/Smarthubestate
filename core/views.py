import csv
import json
import math
import secrets
from decimal import Decimal, InvalidOperation
from datetime import date
from functools import wraps

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import PasswordChangeView
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse, JsonResponse
from django.db import transaction
from django.db.models import Count, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from .billing import lease_balance, next_due_date
from .daraja import DarajaError, stk_push
from .notifications import (
    notify_comment,
    notify_request_created,
    notify_request_updated,
    notify_payment_rejected,
    notify_payment_submitted,
    send_payment_receipt,
    send_welcome,
)
from .people import caretakers_of
from .forms import (
    BootstrapPasswordChangeForm,
    CaretakerCreateForm,
    LeaseEndForm,
    MaintenanceCommentForm,
    MaintenanceRequestForm,
    MaintenanceUpdateForm,
    PaymentEditForm,
    PaymentForm,
    PropertyForm,
    TenantEditForm,
    MpesaPayForm,
    TenantPaymentForm,
    TenantRegistrationForm,
    UnitForm,
)
from .models import Lease, MaintenanceRequest, MpesaRequest, Payment, Property, Tenant, Unit, User

OPEN_STATUSES = [MaintenanceRequest.Status.OPEN, MaintenanceRequest.Status.IN_PROGRESS]


def role_required(role):
    """Only let users with this role see the page."""

    def decorator(view):
        @wraps(view)
        @login_required
        def wrapper(request, *args, **kwargs):
            if request.user.role != role:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


@login_required
def home(request):
    targets = {
        User.Role.LANDLORD: "landlord_dashboard",
        User.Role.CARETAKER: "caretaker_dashboard",
        User.Role.TENANT: "tenant_dashboard",
    }
    return redirect(targets[request.user.role])


@role_required(User.Role.LANDLORD)
def landlord_dashboard(request):
    properties = Property.objects.filter(landlord=request.user)
    units = Unit.objects.filter(rental_property__in=properties)
    context = {
        "properties": properties,
        "property_count": properties.count(),
        "unit_count": units.count(),
        "occupied_count": Lease.objects.filter(unit__in=units, is_active=True).count(),
        "open_requests": MaintenanceRequest.objects.filter(
            unit__in=units, status__in=OPEN_STATUSES
        ).count(),
    }
    return render(request, "core/landlord_dashboard.html", context)


@role_required(User.Role.CARETAKER)
def caretaker_dashboard(request):
    requests_qs = MaintenanceRequest.objects.filter(
        unit__rental_property__caretaker=request.user, status__in=OPEN_STATUSES
    ).select_related("unit", "tenant__user")
    context = {
        "properties": Property.objects.filter(caretaker=request.user),
        "open_requests": requests_qs[:10],
        "open_count": requests_qs.count(),
    }
    return render(request, "core/caretaker_dashboard.html", context)


@role_required(User.Role.TENANT)
def tenant_dashboard(request):
    tenant = Tenant.objects.filter(user=request.user).first()
    lease = None
    payments = []
    billing = None
    maintenance = []
    if tenant:
        lease = tenant.leases.filter(is_active=True).select_related("unit__rental_property").first()
        payments = Payment.objects.filter(lease__tenant=tenant)[:5]
        if lease:
            expected, paid, balance = lease_balance(lease)
            billing = {
                "expected": expected,
                "paid": paid,
                "balance": balance,
                "next_due": next_due_date(lease),
            }
        maintenance = tenant.maintenance_requests.all()[:5]
    context = {
        "tenant": tenant,
        "lease": lease,
        "payments": payments,
        "maintenance": maintenance,
        "billing": billing,
    }
    return render(request, "core/tenant_dashboard.html", context)

@role_required(User.Role.LANDLORD)
def property_list(request):
    properties = Property.objects.filter(landlord=request.user).annotate(unit_count=Count("units"))
    return render(request, "core/property_list.html", {"properties": properties})


@role_required(User.Role.LANDLORD)
def property_create(request):
    form = PropertyForm(request.POST or None, landlord=request.user)
    if request.method == "POST" and form.is_valid():
        new_property = form.save(commit=False)
        new_property.landlord = request.user
        new_property.save()
        messages.success(request, f"{new_property.name} added.")
        return redirect("property_detail", pk=new_property.pk)
    return render(request, "core/property_form.html", {"form": form})


@role_required(User.Role.LANDLORD)
def property_detail(request, pk):
    rental_property = get_object_or_404(Property, pk=pk, landlord=request.user)
    form = UnitForm(request.POST or None, instance=Unit(rental_property=rental_property))
    if request.method == "POST" and form.is_valid():
        unit = form.save()
        messages.success(request, f"Unit {unit.unit_number} added.")
        return redirect("property_detail", pk=rental_property.pk)
    context = {
        "rental_property": rental_property,
        "units": rental_property.units.all(),
        "form": form,
    }
    return render(request, "core/property_detail.html", context)


@role_required(User.Role.LANDLORD)
def tenant_list(request):
    leases = (
        Lease.objects.filter(unit__rental_property__landlord=request.user)
        .select_related("tenant__user", "unit__rental_property")
        .order_by("-is_active", "-start_date")
    )
    return render(request, "core/tenant_list.html", {"leases": leases})


@role_required(User.Role.LANDLORD)
def tenant_create(request):
    form = TenantRegistrationForm(request.POST or None, landlord=request.user)
    if request.method == "POST" and form.is_valid():
        tenant, lease, password = form.save()
        send_welcome(request, tenant.user)
        messages.success(
            request,
            f"{tenant} registered in {lease.unit}. Username: {tenant.user.username}, "
            f"temporary password: {password} (shown once, so note it down). They must choose a new password when they first log in.",
        )
        return redirect("tenant_list")
    context = {"form": form, "has_units": form.fields["unit"].queryset.exists()}
    return render(request, "core/tenant_form.html", context)

@role_required(User.Role.LANDLORD)
def payment_list(request):
    leases = Lease.objects.filter(
        unit__rental_property__landlord=request.user, is_active=True
    ).select_related("tenant__user", "unit__rental_property")
    arrears = []
    for lease in leases:
        expected, paid, balance = lease_balance(lease)
        if balance > 0:
            arrears.append({"lease": lease, "expected": expected, "paid": paid, "balance": balance})
    arrears.sort(key=lambda row: row["balance"], reverse=True)
    all_payments = Payment.objects.filter(
        lease__unit__rental_property__landlord=request.user
    ).select_related("lease__tenant__user", "lease__unit__rental_property")
    context = {
        "arrears": arrears,
        "pending": all_payments.filter(status=Payment.Status.PENDING).order_by("created_at"),
        "payments": all_payments.filter(status=Payment.Status.CONFIRMED)[:50],
    }
    return render(request, "core/payment_list.html", context)


@role_required(User.Role.LANDLORD)
def payment_create(request):
    form = PaymentForm(request.POST or None, landlord=request.user)
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.recorded_by = request.user
        payment.save()
        send_payment_receipt(request, payment)
        messages.success(request, f"Recorded KES {payment.amount} from {payment.lease.tenant}.")
        return redirect("payment_list")
    context = {"form": form, "has_leases": form.fields["lease"].queryset.exists()}
    return render(request, "core/payment_form.html", context)

def maintenance_queryset(user):
    """The maintenance requests this user is allowed to see."""
    queryset = MaintenanceRequest.objects.select_related(
        "unit__rental_property", "tenant__user", "assigned_to"
    )
    if user.role == User.Role.LANDLORD:
        return queryset.filter(unit__rental_property__landlord=user)
    if user.role == User.Role.CARETAKER:
        return queryset.filter(unit__rental_property__caretaker=user)
    return queryset.filter(tenant__user=user)


@login_required
def maintenance_list(request):
    maintenance_requests = maintenance_queryset(request.user)
    status = request.GET.get("status", "")
    if status in MaintenanceRequest.Status.values:
        maintenance_requests = maintenance_requests.filter(status=status)
    context = {
        "maintenance_requests": maintenance_requests,
        "status": status,
        "statuses": MaintenanceRequest.Status.choices,
    }
    return render(request, "core/maintenance_list.html", context)


@role_required(User.Role.TENANT)
def maintenance_create(request):
    tenant = Tenant.objects.filter(user=request.user).first()
    lease = None
    if tenant:
        lease = tenant.leases.filter(is_active=True).select_related("unit").first()
    form = MaintenanceRequestForm(request.POST or None)
    if lease and request.method == "POST" and form.is_valid():
        new_request = form.save(commit=False)
        new_request.tenant = tenant
        new_request.unit = lease.unit
        new_request.save()
        notify_request_created(request, new_request)
        messages.success(request, "Your request has been submitted.")
        return redirect("maintenance_detail", pk=new_request.pk)
    return render(request, "core/maintenance_form.html", {"form": form, "lease": lease})


@login_required
def maintenance_detail(request, pk):
    item = get_object_or_404(maintenance_queryset(request.user), pk=pk)
    can_manage = request.user.role in (User.Role.LANDLORD, User.Role.CARETAKER)
    comment_form = MaintenanceCommentForm()
    update_form = MaintenanceUpdateForm(instance=item, user=request.user) if can_manage else None

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "comment":
            comment_form = MaintenanceCommentForm(request.POST)
            if comment_form.is_valid():
                comment = comment_form.save(commit=False)
                comment.request = item
                comment.author = request.user
                comment.save()
                notify_comment(request, item, comment)
                return redirect("maintenance_detail", pk=item.pk)
        elif action == "update" and can_manage:
            old_status, old_assignee = item.status, item.assigned_to_id
            update_form = MaintenanceUpdateForm(request.POST, instance=item, user=request.user)
            if update_form.is_valid():
                update_form.save()
                notify_request_updated(request, item, old_status, old_assignee)
                messages.success(request, "Request updated.")
                return redirect("maintenance_detail", pk=item.pk)

    context = {
        "item": item,
        "comments": item.comments.select_related("author"),
        "comment_form": comment_form,
        "update_form": update_form,
        "can_manage": can_manage,
    }
    return render(request, "core/maintenance_detail.html", context)

class ChangePasswordView(PasswordChangeView):
    form_class = BootstrapPasswordChangeForm
    template_name = "registration/password_change.html"
    success_url = reverse_lazy("home")

    def form_valid(self, form):
        response = super().form_valid(form)
        user = self.request.user
        if user.must_change_password:
            user.must_change_password = False
            user.save(update_fields=["must_change_password"])
        messages.success(self.request, "Your password has been changed.")
        return response


@role_required(User.Role.LANDLORD)
def caretaker_list(request):
    rows = [
        {"caretaker": c, "properties": c.managed_properties.filter(landlord=request.user)}
        for c in caretakers_of(request.user)
    ]
    return render(request, "core/caretaker_list.html", {"rows": rows})


@role_required(User.Role.LANDLORD)
def caretaker_create(request):
    form = CaretakerCreateForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user, password = form.save(request.user)
        send_welcome(request, user)
        messages.success(
            request,
            f"{user.get_full_name()} added as a caretaker. Username: {user.username}, "
            f"temporary password: {password} (shown once, they must choose a new one at first login).",
        )
        return redirect("caretaker_list")
    return render(request, "core/caretaker_form.html", {"form": form})


@role_required(User.Role.LANDLORD)
def property_edit(request, pk):
    rental_property = get_object_or_404(Property, pk=pk, landlord=request.user)
    form = PropertyForm(request.POST or None, instance=rental_property, landlord=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{rental_property.name} updated.")
        return redirect("property_detail", pk=rental_property.pk)
    context = {"form": form, "heading": f"Edit {rental_property.name}"}
    return render(request, "core/property_form.html", context)

def landlord_tenant_or_404(user, pk):
    queryset = (
        Tenant.objects.filter(leases__unit__rental_property__landlord=user)
        .distinct()
        .select_related("user")
    )
    return get_object_or_404(queryset, pk=pk)


@role_required(User.Role.LANDLORD)
def tenant_detail(request, pk):
    tenant = landlord_tenant_or_404(request.user, pk)
    leases = list(
        tenant.leases.filter(unit__rental_property__landlord=request.user)
        .select_related("unit__rental_property")
        .order_by("-is_active", "-start_date")
    )
    active_lease = next((item for item in leases if item.is_active), None)
    billing = None
    if active_lease:
        expected, paid, balance = lease_balance(active_lease)
        billing = {
            "expected": expected,
            "paid": paid,
            "balance": balance,
            "next_due": next_due_date(active_lease),
        }
    context = {
        "tenant": tenant,
        "leases": leases,
        "active_lease": active_lease,
        "billing": billing,
        "payments": Payment.objects.filter(lease__in=leases).select_related(
            "lease__unit__rental_property"
        )[:20],
        "maintenance": tenant.maintenance_requests.filter(
            unit__rental_property__landlord=request.user
        ).select_related("unit__rental_property")[:10],
    }
    return render(request, "core/tenant_detail.html", context)


@role_required(User.Role.LANDLORD)
def tenant_edit(request, pk):
    tenant = landlord_tenant_or_404(request.user, pk)
    form = TenantEditForm(request.POST or None, tenant=tenant)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"{tenant} updated.")
        return redirect("tenant_detail", pk=tenant.pk)
    context = {
        "form": form,
        "heading": f"Edit {tenant}",
        "cancel_url": reverse("tenant_detail", args=[tenant.pk]),
    }
    return render(request, "core/simple_form.html", context)


@role_required(User.Role.LANDLORD)
def lease_end(request, pk):
    lease = get_object_or_404(
        Lease.objects.select_related("tenant__user", "unit__rental_property"),
        pk=pk,
        unit__rental_property__landlord=request.user,
        is_active=True,
    )
    form = LeaseEndForm(request.POST or None, lease=lease)
    if request.method == "POST" and form.is_valid():
        lease.is_active = False
        lease.end_date = form.cleaned_data["end_date"]
        lease.save()
        messages.success(
            request, f"The lease for {lease.tenant} in {lease.unit} has ended. The unit is now vacant."
        )
        return redirect("tenant_detail", pk=lease.tenant_id)
    expected, paid, balance = lease_balance(lease)
    return render(request, "core/lease_end.html", {"lease": lease, "form": form, "balance": balance})


@role_required(User.Role.LANDLORD)
def unit_edit(request, pk):
    unit = get_object_or_404(Unit, pk=pk, rental_property__landlord=request.user)
    form = UnitForm(request.POST or None, instance=unit)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, f"Unit {unit.unit_number} updated.")
        return redirect("property_detail", pk=unit.rental_property_id)
    context = {
        "form": form,
        "heading": f"Edit unit {unit.unit_number}",
        "cancel_url": reverse("property_detail", args=[unit.rental_property_id]),
    }
    return render(request, "core/simple_form.html", context)


@role_required(User.Role.LANDLORD)
def unit_delete(request, pk):
    unit = get_object_or_404(Unit, pk=pk, rental_property__landlord=request.user)
    property_pk = unit.rental_property_id
    if unit.leases.exists():
        messages.warning(request, "This unit has lease history, so it can't be deleted.")
        return redirect("property_detail", pk=property_pk)
    if request.method == "POST":
        number = unit.unit_number
        unit.delete()
        messages.success(request, f"Unit {number} deleted.")
        return redirect("property_detail", pk=property_pk)
    context = {
        "heading": f"Delete unit {unit.unit_number}?",
        "message": "This removes the unit from the property. It can't be undone.",
        "button": "Delete unit",
        "cancel_url": reverse("property_detail", args=[property_pk]),
    }
    return render(request, "core/confirm.html", context)


def landlord_payment_or_404(user, pk):
    queryset = Payment.objects.select_related("lease__tenant__user", "lease__unit__rental_property")
    return get_object_or_404(queryset, pk=pk, lease__unit__rental_property__landlord=user)


@role_required(User.Role.LANDLORD)
def payment_edit(request, pk):
    payment = landlord_payment_or_404(request.user, pk)
    form = PaymentEditForm(request.POST or None, instance=payment)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Payment updated.")
        return redirect("payment_list")
    context = {
        "form": form,
        "heading": f"Edit payment from {payment.lease.tenant}",
        "cancel_url": reverse("payment_list"),
    }
    return render(request, "core/simple_form.html", context)


@role_required(User.Role.LANDLORD)
def payment_delete(request, pk):
    payment = landlord_payment_or_404(request.user, pk)
    if request.method == "POST":
        payment.delete()
        messages.success(request, "Payment deleted.")
        return redirect("payment_list")
    context = {
        "heading": "Delete this payment?",
        "message": (
            f"KES {payment.amount} from {payment.lease.tenant} for {payment.period:%B %Y}. "
            "Deleting it increases what the tenant owes. It can't be undone."
        ),
        "button": "Delete payment",
        "cancel_url": reverse("payment_list"),
    }
    return render(request, "core/confirm.html", context)

def parse_month(value):
    """Turn '2026-11' into the first day of that month. Defaults to this month."""
    try:
        year, month = value.split("-")
        return date(int(year), int(month), 1)
    except (ValueError, AttributeError):
        return timezone.localdate().replace(day=1)


def shift_month(first, step):
    index = first.year * 12 + (first.month - 1) + step
    return date(index // 12, index % 12 + 1, 1)


def safe_cell(value):
    """Stops spreadsheet programs from treating text as a formula."""
    text = str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def month_payments(user, first):
    return Payment.objects.filter(
        lease__unit__rental_property__landlord=user,
        status=Payment.Status.CONFIRMED,
        paid_on__gte=first,
        paid_on__lt=shift_month(first, 1),
    )


def arrears_rows(user):
    leases = Lease.objects.filter(
        unit__rental_property__landlord=user, is_active=True
    ).select_related("tenant__user", "unit__rental_property")
    rows = []
    for lease in leases:
        expected, paid, balance = lease_balance(lease)
        if balance > 0:
            rows.append({"lease": lease, "expected": expected, "paid": paid, "balance": balance})
    rows.sort(key=lambda row: row["balance"], reverse=True)
    return rows


@role_required(User.Role.LANDLORD)
def reports(request):
    first = parse_month(request.GET.get("month", ""))
    payments = month_payments(request.user, first)
    grouped = (
        payments.values("lease__unit__rental_property__name")
        .annotate(total=Sum("amount"), count=Count("id"))
        .order_by("lease__unit__rental_property__name")
    )
    by_property = [
        {"name": row["lease__unit__rental_property__name"], "total": row["total"], "count": row["count"]}
        for row in grouped
    ]
    active = Lease.objects.filter(unit__rental_property__landlord=request.user, is_active=True)
    unit_count = Unit.objects.filter(rental_property__landlord=request.user).count()
    occupied = active.count()
    arrears = arrears_rows(request.user)
    context = {
        "month_value": f"{first:%Y-%m}",
        "month_label": f"{first:%B %Y}",
        "prev_value": f"{shift_month(first, -1):%Y-%m}",
        "next_value": f"{shift_month(first, 1):%Y-%m}",
        "total_collected": payments.aggregate(total=Sum("amount"))["total"] or 0,
        "payment_count": payments.count(),
        "expected_monthly": active.aggregate(total=Sum("rent_amount"))["total"] or 0,
        "unit_count": unit_count,
        "occupied_count": occupied,
        "occupancy": round(occupied * 100 / unit_count) if unit_count else 0,
        "by_property": by_property,
        "arrears": arrears,
        "total_owed": sum((row["balance"] for row in arrears), 0),
    }
    return render(request, "core/reports.html", context)


@role_required(User.Role.LANDLORD)
def payments_csv(request):
    first = parse_month(request.GET.get("month", ""))
    payments = month_payments(request.user, first).select_related(
        "lease__tenant__user", "lease__unit__rental_property"
    ).order_by("paid_on")
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="payments-{first:%Y-%m}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        ["Date paid", "Property", "Unit", "Tenant", "Rent month", "Amount (KES)", "Method", "Reference"]
    )
    for p in payments:
        writer.writerow(
            [
                p.paid_on,
                safe_cell(p.lease.unit.rental_property.name),
                safe_cell(p.lease.unit.unit_number),
                safe_cell(p.lease.tenant),
                f"{p.period:%Y-%m}",
                p.amount,
                p.get_method_display(),
                safe_cell(p.reference),
            ]
        )
    return response


@role_required(User.Role.LANDLORD)
def arrears_csv(request):
    response = HttpResponse(content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="arrears-{timezone.localdate():%Y-%m-%d}.csv"'
    response.write("\ufeff")
    writer = csv.writer(response)
    writer.writerow(
        ["Property", "Unit", "Tenant", "Phone", "Monthly rent (KES)", "Due so far (KES)", "Paid (KES)", "Owed (KES)"]
    )
    for row in arrears_rows(request.user):
        lease = row["lease"]
        writer.writerow(
            [
                safe_cell(lease.unit.rental_property.name),
                safe_cell(lease.unit.unit_number),
                safe_cell(lease.tenant),
                safe_cell(lease.tenant.user.phone),
                lease.rent_amount,
                row["expected"],
                row["paid"],
                row["balance"],
            ]
        )
    return response

@role_required(User.Role.TENANT)
def pay_rent(request):
    tenant = Tenant.objects.filter(user=request.user).first()
    lease = None
    if tenant:
        lease = (
            tenant.leases.filter(is_active=True)
            .select_related("unit__rental_property__landlord")
            .first()
        )
    if lease is None:
        return render(request, "core/pay_rent.html", {"lease": None})

    rental_property = lease.unit.rental_property
    expected, paid, balance = lease_balance(lease)
    initial_amount = balance if balance > 0 else lease.rent_amount
    form = TenantPaymentForm(request.POST or None, initial={"amount": initial_amount})
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.lease = lease
        payment.status = Payment.Status.PENDING
        payment.recorded_by = request.user
        payment.save()
        notify_payment_submitted(request, payment)
        messages.success(request, "Thank you. Your landlord will check and confirm your payment.")
        return redirect("tenant_dashboard")
    context = {
        "lease": lease,
        "rental_property": rental_property,
        "balance": balance,
        "form": form,
        "mpesa_enabled": settings.MPESA_ENABLED,
        "mpesa_form": MpesaPayForm(
            initial={"phone": request.user.phone, "amount": math.ceil(initial_amount)}
        ),
        "stk_requests": lease.mpesa_requests.all()[:5],
        "has_pending_stk": lease.mpesa_requests.filter(
            status=MpesaRequest.Status.PENDING
        ).exists(),
        "has_instructions": bool(
            rental_property.mpesa_paybill
            or rental_property.mpesa_till
            or rental_property.bank_account_number
        ),
    }
    return render(request, "core/pay_rent.html", context)


@role_required(User.Role.LANDLORD)
@require_POST
def payment_review(request, pk):
    payment = landlord_payment_or_404(request.user, pk)
    if payment.status != Payment.Status.PENDING:
        messages.warning(request, "That payment has already been reviewed.")
        return redirect("payment_list")
    decision = request.POST.get("decision")
    if decision == "confirm":
        payment.status = Payment.Status.CONFIRMED
        payment.save(update_fields=["status"])
        send_payment_receipt(request, payment)
        messages.success(request, "Payment confirmed. The tenant has been sent a receipt.")
    elif decision == "reject":
        payment.status = Payment.Status.REJECTED
        payment.save(update_fields=["status"])
        notify_payment_rejected(request, payment)
        messages.success(request, "Payment rejected. The tenant has been notified.")
    return redirect("payment_list")

@role_required(User.Role.TENANT)
@require_POST
def mpesa_pay(request):
    if not settings.MPESA_ENABLED:
        messages.warning(request, "Paying with M-Pesa here is not switched on yet.")
        return redirect("pay_rent")
    tenant = Tenant.objects.filter(user=request.user).first()
    lease = tenant.leases.filter(is_active=True).select_related("unit").first() if tenant else None
    if lease is None:
        return redirect("pay_rent")

    form = MpesaPayForm(request.POST)
    if not form.is_valid():
        problems = " ".join(error for errors in form.errors.values() for error in errors)
        messages.warning(request, problems)
        return redirect("pay_rent")

    callback_url = (
        f"{settings.MPESA_CALLBACK_BASE.rstrip('/')}/pay/callback/{settings.MPESA_CALLBACK_TOKEN}/"
    )
    try:
        data = stk_push(
            phone=form.cleaned_data["phone"],
            amount=form.cleaned_data["amount"],
            account_reference=lease.unit.unit_number,
            description="Rent",
            callback_url=callback_url,
        )
    except DarajaError as error:
        messages.warning(request, str(error))
        return redirect("pay_rent")

    MpesaRequest.objects.create(
        lease=lease,
        phone=form.cleaned_data["phone"],
        amount=form.cleaned_data["amount"],
        merchant_request_id=data.get("MerchantRequestID", ""),
        checkout_request_id=data["CheckoutRequestID"],
    )
    messages.success(request, "Check your phone and enter your M-Pesa PIN to finish paying.")
    return redirect("pay_rent")


@csrf_exempt
@require_POST
def mpesa_callback(request, token):
    """Safaricom calls this with the result of an STK Push."""
    if not settings.MPESA_ENABLED or not secrets.compare_digest(
        token, settings.MPESA_CALLBACK_TOKEN
    ):
        raise Http404
    accepted = JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})
    try:
        data = json.loads(request.body)["Body"]["stkCallback"]
        checkout_id = data["CheckoutRequestID"]
        result_code = int(data["ResultCode"])
    except (ValueError, KeyError, TypeError):
        return accepted

    with transaction.atomic():
        stk = (
            MpesaRequest.objects.select_for_update()
            .select_related("lease__tenant__user", "lease__unit__rental_property")
            .filter(checkout_request_id=checkout_id, status=MpesaRequest.Status.PENDING)
            .first()
        )
        if stk is None:
            return accepted
        stk.result_code = result_code
        stk.result_desc = str(data.get("ResultDesc", ""))[:255]
        if result_code != 0:
            stk.status = (
                MpesaRequest.Status.CANCELLED if result_code == 1032 else MpesaRequest.Status.FAILED
            )
            stk.save()
            return accepted

        items = {
            item.get("Name"): item.get("Value")
            for item in (data.get("CallbackMetadata") or {}).get("Item", [])
            if isinstance(item, dict)
        }
        receipt = str(items.get("MpesaReceiptNumber", "")).strip().upper()
        try:
            amount = Decimal(str(items.get("Amount")))
        except (InvalidOperation, ValueError):
            amount = stk.amount
        payment = None
        if receipt and not Payment.objects.filter(reference__iexact=receipt).exists():
            today = timezone.localdate()
            payment = Payment.objects.create(
                lease=stk.lease,
                amount=amount,
                paid_on=today,
                period=today.replace(day=1),
                method=Payment.Method.MPESA,
                reference=receipt,
                status=Payment.Status.CONFIRMED,
            )
        stk.status = MpesaRequest.Status.SUCCESS
        stk.receipt = receipt
        stk.payment = payment
        stk.save()

    if payment:
        send_payment_receipt(request, payment)
    return accepted