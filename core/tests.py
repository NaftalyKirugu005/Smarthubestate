from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from .billing import lease_balance, months_due, next_due_date
from .forms import PaymentForm
from .models import Lease, Notification, Payment, Property, Tenant, Unit, User


def make_landlord(username="landlord"):
    return User.objects.create_user(
        username=username,
        password="pass-12345",
        role=User.Role.LANDLORD,
        email=f"{username}@example.com",
    )


class BillingTests(TestCase):
    def setUp(self):
        landlord = make_landlord()
        self.property = Property.objects.create(landlord=landlord, name="Greenview", address="Thika")
        self.unit = Unit.objects.create(
            rental_property=self.property, unit_number="A1", monthly_rent=Decimal("10000")
        )
        tenant_user = User.objects.create_user(
            username="tenant",
            password="pass-12345",
            role=User.Role.TENANT,
            email="tenant@example.com",
            first_name="Tina",
        )
        self.tenant = Tenant.objects.create(user=tenant_user)
        self.lease = Lease.objects.create(
            tenant=self.tenant,
            unit=self.unit,
            start_date=date(2026, 1, 1),
            rent_amount=Decimal("10000"),
            due_day=5,
        )

    def test_months_due_counts_due_days_up_to_today(self):
        self.assertEqual(months_due(self.lease, date(2026, 1, 4)), 0)
        self.assertEqual(months_due(self.lease, date(2026, 1, 5)), 1)
        self.assertEqual(months_due(self.lease, date(2026, 3, 10)), 3)

    def test_rent_before_the_lease_started_is_not_due(self):
        self.lease.start_date = date(2026, 1, 10)
        self.assertEqual(months_due(self.lease, date(2026, 3, 6)), 2)

    def test_months_due_stops_when_the_lease_ends(self):
        self.lease.end_date = date(2026, 2, 10)
        self.assertEqual(months_due(self.lease, date(2026, 6, 1)), 2)

    def test_balance_with_a_part_payment(self):
        Payment.objects.create(
            lease=self.lease,
            amount=Decimal("12000"),
            paid_on=date(2026, 2, 6),
            period=date(2026, 2, 1),
        )
        expected, paid, balance = lease_balance(self.lease, date(2026, 3, 10))
        self.assertEqual(expected, Decimal("30000"))
        self.assertEqual(paid, Decimal("12000"))
        self.assertEqual(balance, Decimal("18000"))

    def test_next_due_date(self):
        self.assertEqual(next_due_date(self.lease, date(2026, 3, 1)), date(2026, 3, 5))
        self.assertEqual(next_due_date(self.lease, date(2026, 3, 10)), date(2026, 4, 5))
        self.lease.end_date = date(2026, 3, 31)
        self.assertIsNone(next_due_date(self.lease, date(2026, 3, 10)))

    def test_a_unit_cannot_have_two_active_leases(self):
        with transaction.atomic():
            with self.assertRaises(IntegrityError):
                Lease.objects.create(
                    tenant=self.tenant,
                    unit=self.unit,
                    start_date=date(2026, 2, 1),
                    rent_amount=Decimal("5000"),
                    due_day=5,
                )

    def test_duplicate_payment_reference_is_rejected(self):
        Payment.objects.create(
            lease=self.lease,
            amount=Decimal("1000"),
            paid_on=date(2026, 2, 1),
            period=date(2026, 2, 1),
            reference="ABC123",
        )
        form = PaymentForm(
            {
                "lease": self.lease.pk,
                "amount": "500",
                "paid_on": "2026-02-02",
                "period": "2026-02-01",
                "method": "mpesa",
                "reference": "abc123",
            },
            landlord=self.property.landlord,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("reference", form.errors)


class AccessTests(TestCase):
    def setUp(self):
        self.landlord_a = make_landlord("landlord_a")
        self.landlord_b = make_landlord("landlord_b")
        self.property_a = Property.objects.create(landlord=self.landlord_a, name="A", address="x")
        self.tenant_user = User.objects.create_user(
            username="tenant", password="pass-12345", role=User.Role.TENANT
        )

    def test_tenant_cannot_open_the_landlord_dashboard(self):
        self.client.login(username="tenant", password="pass-12345")
        self.assertEqual(self.client.get(reverse("landlord_dashboard")).status_code, 403)

    def test_landlord_cannot_open_another_landlords_property(self):
        self.client.login(username="landlord_b", password="pass-12345")
        response = self.client.get(reverse("property_detail", args=[self.property_a.pk]))
        self.assertEqual(response.status_code, 404)

    def test_anonymous_users_are_sent_to_login(self):
        response = self.client.get(reverse("landlord_dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.url)

    def test_temporary_password_forces_a_change_first(self):
        self.tenant_user.must_change_password = True
        self.tenant_user.save()
        self.client.login(username="tenant", password="pass-12345")
        response = self.client.get(reverse("home"))
        self.assertRedirects(response, reverse("password_change"), fetch_redirect_response=False)


class ReminderTests(TestCase):
    def test_overdue_reminder_is_sent_once(self):
        landlord = make_landlord()
        rental_property = Property.objects.create(landlord=landlord, name="G", address="x")
        unit = Unit.objects.create(
            rental_property=rental_property, unit_number="A1", monthly_rent=Decimal("10000")
        )
        user = User.objects.create_user(
            username="tenant",
            password="pass-12345",
            role=User.Role.TENANT,
            email="tenant@example.com",
        )
        tenant = Tenant.objects.create(user=user)
        Lease.objects.create(
            tenant=tenant,
            unit=unit,
            start_date=timezone.localdate() - timedelta(days=100),
            rent_amount=Decimal("10000"),
            due_day=5,
        )

        call_command("send_rent_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("overdue", mail.outbox[0].subject.lower())
        sent = Notification.objects.filter(recipient=user, status=Notification.Status.SENT)
        self.assertEqual(sent.count(), 1)

        call_command("send_rent_reminders", stdout=StringIO())
        self.assertEqual(len(mail.outbox), 1)