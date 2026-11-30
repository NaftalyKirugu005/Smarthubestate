import re

from django import forms
from django.contrib.auth import password_validation
from django.contrib.auth.forms import PasswordChangeForm
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import get_random_string

from .daraja import DarajaError, normalize_phone
from .people import caretakers_of
from .models import (
    Lease,
    MaintenanceComment,
    MaintenanceRequest,
    Payment,
    Property,
    Tenant,
    Unit,
    User,
)


class BootstrapFormMixin:
    """Gives every field Bootstrap styling."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for field in self.fields.values():
            css = "form-select" if isinstance(field.widget, forms.Select) else "form-control"
            field.widget.attrs["class"] = css


class PropertyForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Property
        fields = [
            "name",
            "address",
            "caretaker",
            "mpesa_paybill",
            "mpesa_till",
            "bank_name",
            "bank_account_name",
            "bank_account_number",
            "payment_notes",
        ]

    def __init__(self, *args, landlord, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["caretaker"].queryset = caretakers_of(landlord)


class UnitForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Unit
        fields = ["unit_number", "monthly_rent", "bedrooms"]

    def clean_unit_number(self):
        number = self.cleaned_data["unit_number"].strip()
        exists = (
            Unit.objects.filter(
                rental_property=self.instance.rental_property, unit_number__iexact=number
            )
            .exclude(pk=self.instance.pk)
            .exists()
        )
        if exists:
            raise ValidationError("This property already has a unit with that number.")
        return number


class TenantRegistrationForm(BootstrapFormMixin, forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    username = forms.CharField(max_length=150, help_text="The tenant uses this to log in.")
    email = forms.EmailField(required=False)
    phone = forms.CharField(max_length=20, help_text="e.g. +254712345678")
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Optional. Leave blank and one is generated for you.",
    )
    national_id = forms.CharField(max_length=20, required=False, label="National ID")
    emergency_contact_name = forms.CharField(max_length=120, required=False)
    emergency_contact_phone = forms.CharField(max_length=20, required=False)
    unit = forms.ModelChoiceField(queryset=Unit.objects.none(), help_text="Only vacant units are listed.")
    start_date = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}), initial=timezone.localdate
    )
    rent_amount = forms.DecimalField(
        max_digits=10,
        decimal_places=2,
        min_value=0,
        required=False,
        label="Monthly rent (KES)",
        help_text="Leave blank to use the unit's monthly rent.",
    )
    due_day = forms.IntegerField(
        min_value=1, max_value=28, initial=5, help_text="Day of the month rent is due (1-28)."
    )
    deposit = forms.DecimalField(
        max_digits=10, decimal_places=2, min_value=0, initial=0, label="Deposit (KES)"
    )

    def __init__(self, *args, landlord, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["unit"].queryset = (
            Unit.objects.filter(rental_property__landlord=landlord)
            .exclude(leases__is_active=True)
            .select_related("rental_property")
            .order_by("rental_property__name", "unit_number")
        )

    def clean_password(self):
        password = self.cleaned_data["password"]
        if password:
            password_validation.validate_password(password)
        return password

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("That username is already taken.")
        return username

    def clean_unit(self):
        unit = self.cleaned_data["unit"]
        if unit.is_occupied:
            raise ValidationError("That unit already has an active lease.")
        return unit

    def save(self):
        data = self.cleaned_data
        password = data["password"] or get_random_string(10)
        unit = data["unit"]
        rent = data["rent_amount"] if data["rent_amount"] is not None else unit.monthly_rent
        with transaction.atomic():
            user = User.objects.create_user(
                username=data["username"],
                email=data["email"],
                password=password,
                first_name=data["first_name"],
                last_name=data["last_name"],
                role=User.Role.TENANT,
                phone=data["phone"],
                must_change_password=True,
            )
            tenant = Tenant.objects.create(
                user=user,
                national_id=data["national_id"],
                emergency_contact_name=data["emergency_contact_name"],
                emergency_contact_phone=data["emergency_contact_phone"],
            )
            lease = Lease.objects.create(
                tenant=tenant,
                unit=unit,
                start_date=data["start_date"],
                rent_amount=rent,
                due_day=data["due_day"],
                deposit=data["deposit"],
            )
        return tenant, lease, password

class PaymentForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["lease", "amount", "paid_on", "period", "method", "bank_name", "reference"]
        widgets = {
            "paid_on": forms.DateInput(attrs={"type": "date"}),
            "period": forms.DateInput(attrs={"type": "date"}),
        }
        labels = {"amount": "Amount (KES)", "paid_on": "Date paid", "period": "Rent month"}
        help_texts = {
            "period": "Pick any day in the month this payment is for.",
            "reference": "M-Pesa confirmation code or bank reference.",
        }

    def __init__(self, *args, landlord, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["lease"].queryset = (
            Lease.objects.filter(unit__rental_property__landlord=landlord, is_active=True)
            .select_related("tenant__user", "unit__rental_property")
            .order_by("unit__rental_property__name", "unit__unit_number")
        )
        self.fields["paid_on"].initial = timezone.localdate
        self.fields["period"].initial = timezone.localdate

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise ValidationError("The amount must be more than zero.")
        return amount

    def clean_period(self):
        return self.cleaned_data["period"].replace(day=1)

    def clean_reference(self):
        reference = self.cleaned_data["reference"].strip()
        if reference and Payment.objects.filter(reference__iexact=reference).exists():
            raise ValidationError("A payment with this reference is already recorded.")
        return reference

class MaintenanceRequestForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenanceRequest
        fields = ["title", "description", "priority"]
        widgets = {"description": forms.Textarea(attrs={"rows": 4})}
        help_texts = {"title": "A short summary, e.g. Kitchen tap is leaking."}


class MaintenanceUpdateForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenanceRequest
        fields = ["status", "priority", "assigned_to"]

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        if user.role != User.Role.LANDLORD:
            del self.fields["assigned_to"]
        else:
            self.fields["assigned_to"].required = False
            self.fields["assigned_to"].queryset = caretakers_of(user)
            self.fields["assigned_to"].empty_label = "Unassigned"


class MaintenanceCommentForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = MaintenanceComment
        fields = ["body"]
        widgets = {"body": forms.Textarea(attrs={"rows": 3})}
        labels = {"body": "Add a comment"}

class BootstrapPasswordChangeForm(BootstrapFormMixin, PasswordChangeForm):
    pass


class CaretakerCreateForm(BootstrapFormMixin, forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    username = forms.CharField(max_length=150, help_text="The caretaker uses this to log in.")
    email = forms.EmailField(required=False)
    phone = forms.CharField(max_length=20, help_text="e.g. +254712345678")
    password = forms.CharField(
        required=False,
        widget=forms.PasswordInput(render_value=False),
        help_text="Optional. Leave blank and one is generated for you.",
    )

    def clean_username(self):
        username = self.cleaned_data["username"].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise ValidationError("That username is already taken.")
        return username

    def clean_password(self):
        password = self.cleaned_data["password"]
        if password:
            password_validation.validate_password(password)
        return password

    def save(self, landlord):
        data = self.cleaned_data
        password = data["password"] or get_random_string(10)
        user = User.objects.create_user(
            username=data["username"],
            email=data["email"],
            password=password,
            first_name=data["first_name"],
            last_name=data["last_name"],
            role=User.Role.CARETAKER,
            phone=data["phone"],
            created_by=landlord,
            must_change_password=True,
        )
        return user, password

class TenantEditForm(BootstrapFormMixin, forms.Form):
    first_name = forms.CharField(max_length=150)
    last_name = forms.CharField(max_length=150)
    email = forms.EmailField(required=False)
    phone = forms.CharField(max_length=20)
    national_id = forms.CharField(max_length=20, required=False, label="National ID")
    emergency_contact_name = forms.CharField(max_length=120, required=False)
    emergency_contact_phone = forms.CharField(max_length=20, required=False)

    def __init__(self, *args, tenant, **kwargs):
        kwargs.setdefault(
            "initial",
            {
                "first_name": tenant.user.first_name,
                "last_name": tenant.user.last_name,
                "email": tenant.user.email,
                "phone": tenant.user.phone,
                "national_id": tenant.national_id,
                "emergency_contact_name": tenant.emergency_contact_name,
                "emergency_contact_phone": tenant.emergency_contact_phone,
            },
        )
        super().__init__(*args, **kwargs)
        self.tenant = tenant

    def save(self):
        data = self.cleaned_data
        user = self.tenant.user
        with transaction.atomic():
            user.first_name = data["first_name"]
            user.last_name = data["last_name"]
            user.email = data["email"]
            user.phone = data["phone"]
            user.save()
            self.tenant.national_id = data["national_id"]
            self.tenant.emergency_contact_name = data["emergency_contact_name"]
            self.tenant.emergency_contact_phone = data["emergency_contact_phone"]
            self.tenant.save()
        return self.tenant


class LeaseEndForm(BootstrapFormMixin, forms.Form):
    end_date = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}),
        initial=timezone.localdate,
        label="Move-out date",
    )

    def __init__(self, *args, lease, **kwargs):
        super().__init__(*args, **kwargs)
        self.lease = lease

    def clean_end_date(self):
        end_date = self.cleaned_data["end_date"]
        if end_date < self.lease.start_date:
            raise ValidationError("The move-out date can't be before the lease started.")
        return end_date


class PaymentEditForm(BootstrapFormMixin, forms.ModelForm):
    class Meta:
        model = Payment
        fields = ["amount", "paid_on", "period", "method", "bank_name", "reference"]
        widgets = {
            "paid_on": forms.DateInput(attrs={"type": "date"}),
            "period": forms.DateInput(attrs={"type": "date"}),
        }
        labels = {"amount": "Amount (KES)", "paid_on": "Date paid", "period": "Rent month"}
        help_texts = {"period": "Pick any day in the month this payment is for."}

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise ValidationError("The amount must be more than zero.")
        return amount

    def clean_period(self):
        return self.cleaned_data["period"].replace(day=1)

    def clean_reference(self):
        reference = self.cleaned_data["reference"].strip()
        duplicate = (
            Payment.objects.filter(reference__iexact=reference).exclude(pk=self.instance.pk).exists()
        )
        if reference and duplicate:
            raise ValidationError("A payment with this reference is already recorded.")
        return reference

class TenantPaymentForm(PaymentEditForm):
    """What a tenant fills in to tell their landlord they have paid."""

    class Meta(PaymentEditForm.Meta):
        fields = ["method", "bank_name", "amount", "paid_on", "period", "reference"]
        labels = {
            "amount": "Amount paid (KES)",
            "paid_on": "Date paid",
            "period": "Rent month",
            "reference": "M-Pesa code or reference",
            "bank_name": "Bank",
        }
        help_texts = {
            "period": "Pick any day in the month this payment is for.",
            "reference": "The confirmation code from your M-Pesa SMS, or your bank reference.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        allowed = (Payment.Method.MPESA, Payment.Method.AIRTEL, Payment.Method.BANK)
        self.fields["method"].choices = [c for c in Payment.Method.choices if c[0] in allowed]
        self.fields["paid_on"].initial = timezone.localdate
        self.fields["period"].initial = timezone.localdate

    def clean(self):
        cleaned = super().clean()
        method = cleaned.get("method")
        reference = cleaned.get("reference", "")
        if method and not reference:
            self.add_error(
                "reference", "Enter the confirmation code or reference so your landlord can check it."
            )
        if method == Payment.Method.MPESA and reference:
            code = reference.upper()
            if re.fullmatch(r"[A-Z0-9]{10}", code):
                cleaned["reference"] = code
            else:
                self.add_error(
                    "reference", "M-Pesa codes are 10 letters and numbers, for example SKL4X7QW2A."
                )
        if method == Payment.Method.BANK and not cleaned.get("bank_name"):
            self.add_error("bank_name", "Choose the bank.")
        return cleaned

class MpesaPayForm(BootstrapFormMixin, forms.Form):
    phone = forms.CharField(
        label="M-Pesa phone number",
        max_length=20,
        help_text="The Safaricom number that will get the prompt, for example 0712345678.",
    )
    # 250,000 is M-Pesa's limit for one transaction.
    amount = forms.IntegerField(
        label="Amount (KES)", min_value=1, max_value=250000, help_text="Whole shillings."
    )

    def clean_phone(self):
        try:
            return normalize_phone(self.cleaned_data["phone"])
        except DarajaError as error:
            raise ValidationError(str(error))