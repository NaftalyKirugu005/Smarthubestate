from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import PasswordChangeView
from django.core.exceptions import PermissionDenied
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy

from .billing import lease_balance, next_due_date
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
    TenantRegistrationForm,
    UnitForm,
)
from .models import Lease, MaintenanceRequest, Payment, Property, Tenant, Unit, User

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
    payments = Payment.objects.filter(
        lease__unit__rental_property__landlord=request.user
    ).select_related("lease__tenant__user", "lease__unit__rental_property")[:50]
    return render(request, "core/payment_list.html", {"arrears": arrears, "payments": payments})


@role_required(User.Role.LANDLORD)
def payment_create(request):
    form = PaymentForm(request.POST or None, landlord=request.user)
    if request.method == "POST" and form.is_valid():
        payment = form.save(commit=False)
        payment.recorded_by = request.user
        payment.save()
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
                return redirect("maintenance_detail", pk=item.pk)
        elif action == "update" and can_manage:
            update_form = MaintenanceUpdateForm(request.POST, instance=item, user=request.user)
            if update_form.is_valid():
                update_form.save()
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