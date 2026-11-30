"""SmartEstateHub models.

Put this in your app's models.py (for example `estate/models.py`) and add this to settings.py
BEFORE running your first migration:

    AUTH_USER_MODEL = "estate.User"   # replace "estate" with your app's name

If you already ran `migrate` with the default user model, delete db.sqlite3 and the
existing migration files first, because Django cannot switch user models afterwards.
"""

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Q


class User(AbstractUser):
    """One user table for all three roles."""

    class Role(models.TextChoices):
        LANDLORD = "landlord", "Landlord"
        CARETAKER = "caretaker", "Caretaker"
        TENANT = "tenant", "Tenant"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.TENANT)
    phone = models.CharField(max_length=20, blank=True, help_text="e.g. +254712345678")
    must_change_password = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="created_users"
    )

    def __str__(self):
        return f"{self.get_full_name() or self.username} ({self.get_role_display()})"


KENYAN_BANKS = [
    ("equity", "Equity Bank"),
    ("kcb", "KCB Bank"),
    ("coop", "Co-operative Bank"),
    ("ncba", "NCBA Bank"),
    ("absa", "Absa Bank Kenya"),
    ("stanbic", "Stanbic Bank"),
    ("im", "I&M Bank"),
    ("family", "Family Bank"),
    ("dtb", "Diamond Trust Bank (DTB)"),
    ("stanchart", "Standard Chartered Kenya"),
    ("other", "Other bank"),
]


class Property(models.Model):
    landlord = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="properties",
        limit_choices_to={"role": User.Role.LANDLORD},
    )
    caretaker = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="managed_properties",
        limit_choices_to={"role": User.Role.CARETAKER},
    )
    name = models.CharField(max_length=120)
    address = models.CharField(max_length=255)
    mpesa_paybill = models.CharField("M-Pesa Paybill number", max_length=12, blank=True)
    mpesa_till = models.CharField("M-Pesa Till number (Buy Goods)", max_length=12, blank=True)
    bank_name = models.CharField("Bank", max_length=40, blank=True, choices=KENYAN_BANKS)
    bank_account_name = models.CharField("Bank account name", max_length=120, blank=True)
    bank_account_number = models.CharField("Bank account number", max_length=30, blank=True)
    payment_notes = models.CharField(
        "Payment instructions",
        max_length=200,
        blank=True,
        help_text="For example: use your unit number as the account number.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "properties"

    def __str__(self):
        return self.name


class Unit(models.Model):
    rental_property = models.ForeignKey(
        Property,
        on_delete=models.CASCADE,
        related_name="units"
    )

    unit_number = models.CharField(max_length=20)

    monthly_rent = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        help_text="KES"
    )

    bedrooms = models.PositiveSmallIntegerField(default=1)

    @property
    def is_occupied(self):
        return self.leases.filter(is_active=True).exists()

    def __str__(self):
        return f"{self.rental_property.name} - {self.unit_number}"
    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["rental_property", "unit_number"], name="unique_unit_number_per_property"
            )
        ]

    def __str__(self):
        return f"{self.rental_property.name} - {self.unit_number}"

    @property
    def is_occupied(self):
        return self.leases.filter(is_active=True).exists()


class Tenant(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="tenant_profile",
        limit_choices_to={"role": User.Role.TENANT},
    )
    national_id = models.CharField(max_length=20, blank=True)
    emergency_contact_name = models.CharField(max_length=120, blank=True)
    emergency_contact_phone = models.CharField(max_length=20, blank=True)
    registered_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.user.get_full_name() or self.user.username


class Lease(models.Model):
    tenant = models.ForeignKey(Tenant, on_delete=models.PROTECT, related_name="leases")
    unit = models.ForeignKey(Unit, on_delete=models.PROTECT, related_name="leases")
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    rent_amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="KES per month")
    due_day = models.PositiveSmallIntegerField(
        default=5,
        validators=[MinValueValidator(1), MaxValueValidator(28)],
        help_text="Day of the month rent is due (1-28)",
    )
    deposit = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            # A unit can only have one active lease at a time.
            models.UniqueConstraint(
                fields=["unit"], condition=Q(is_active=True), name="one_active_lease_per_unit"
            )
        ]

    def __str__(self):
        return f"{self.tenant} - {self.unit}"


class Payment(models.Model):
    class Method(models.TextChoices):
        MPESA = "mpesa", "M-Pesa"
        AIRTEL = "airtel", "Airtel Money"
        BANK = "bank", "Bank transfer"
        CHEQUE = "cheque", "Cheque"
        CASH = "cash", "Cash"

    class Status(models.TextChoices):
        CONFIRMED = "confirmed", "Confirmed"
        PENDING = "pending", "Awaiting confirmation"
        REJECTED = "rejected", "Rejected"

    lease = models.ForeignKey(Lease, on_delete=models.PROTECT, related_name="payments")
    amount = models.DecimalField(max_digits=10, decimal_places=2, help_text="KES")
    paid_on = models.DateField()
    period = models.DateField(help_text="First day of the month this payment covers")
    method = models.CharField(max_length=10, choices=Method.choices, default=Method.MPESA)
    bank_name = models.CharField(
        max_length=40, blank=True, choices=KENYAN_BANKS, help_text="Only for bank transfers."
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.CONFIRMED)
    reference = models.CharField(
        max_length=40, blank=True, help_text="M-Pesa confirmation code or bank reference"
    )
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-paid_on"]

    def __str__(self):
        return f"KES {self.amount} for {self.lease} ({self.period:%b %Y})"


class MaintenanceRequest(models.Model):
    class Priority(models.TextChoices):
        LOW = "low", "Low"
        MEDIUM = "medium", "Medium"
        HIGH = "high", "High"
        URGENT = "urgent", "Urgent"

    class Status(models.TextChoices):
        OPEN = "open", "Open"
        IN_PROGRESS = "in_progress", "In progress"
        RESOLVED = "resolved", "Resolved"
        CLOSED = "closed", "Closed"

    unit = models.ForeignKey(Unit, on_delete=models.CASCADE, related_name="maintenance_requests")
    tenant = models.ForeignKey(Tenant, on_delete=models.CASCADE, related_name="maintenance_requests")
    title = models.CharField(max_length=150)
    description = models.TextField()
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.OPEN)
    assigned_to = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="assigned_requests",
        limit_choices_to={"role": User.Role.CARETAKER},
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} ({self.get_status_display()})"


class MaintenanceComment(models.Model):
    request = models.ForeignKey(MaintenanceRequest, on_delete=models.CASCADE, related_name="comments")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    body = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class Notification(models.Model):
    """Log of every message the system sends."""

    class Channel(models.TextChoices):
        EMAIL = "email", "Email"
        SMS = "sms", "SMS"

    class Status(models.TextChoices):
        PENDING = "pending", "Pending"
        SENT = "sent", "Sent"
        FAILED = "failed", "Failed"

    recipient = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications"
    )
    channel = models.CharField(max_length=5, choices=Channel.choices)
    subject = models.CharField(max_length=150, blank=True)
    message = models.TextField()
    status = models.CharField(max_length=8, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.get_channel_display()} to {self.recipient} ({self.get_status_display()})"


class MpesaRequest(models.Model):
    """One M-Pesa STK Push prompt sent to a tenant's phone."""

    class Status(models.TextChoices):
        PENDING = "pending", "Waiting for PIN"
        SUCCESS = "success", "Paid"
        FAILED = "failed", "Failed"
        CANCELLED = "cancelled", "Cancelled"

    lease = models.ForeignKey(Lease, on_delete=models.PROTECT, related_name="mpesa_requests")
    phone = models.CharField(max_length=12)
    amount = models.DecimalField(max_digits=10, decimal_places=2)
    merchant_request_id = models.CharField(max_length=60, blank=True)
    checkout_request_id = models.CharField(max_length=60, unique=True)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    result_code = models.IntegerField(null=True, blank=True)
    result_desc = models.CharField(max_length=255, blank=True)
    receipt = models.CharField(max_length=20, blank=True)
    payment = models.OneToOneField(
        Payment, null=True, blank=True, on_delete=models.SET_NULL, related_name="mpesa_request"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"KES {self.amount} from {self.phone} ({self.get_status_display()})"