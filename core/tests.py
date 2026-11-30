import json
from datetime import date, timedelta
from decimal import Decimal
from io import StringIO

from django.core import mail
from django.core.management import call_command
from django.db import IntegrityError, transaction
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from .billing import lease_balance, months_due, next_due_date
from .daraja import DarajaError, normalize_phone
from .forms import PaymentForm, TenantPaymentForm
from .models import Lease, MpesaRequest, Notification, Payment, Property, Tenant, Unit, User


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

class MpesaPaymentTests(TestCase):
    def setUp(self):
        landlord = make_landlord()
        rental_property = Property.objects.create(landlord=landlord, name="G", address="x")
        unit = Unit.objects.create(
            rental_property=rental_property, unit_number="A1", monthly_rent=Decimal("10000")
        )
        user = User.objects.create_user(
            username="tenant", password="pass-12345", role=User.Role.TENANT
        )
        self.tenant = Tenant.objects.create(user=user)
        self.lease = Lease.objects.create(
            tenant=self.tenant,
            unit=unit,
            start_date=date(2026, 1, 1),
            rent_amount=Decimal("10000"),
            due_day=5,
        )

    def form_data(self, **changes):
        data = {
            "method": "mpesa",
            "bank_name": "",
            "amount": "10000",
            "paid_on": "2026-01-06",
            "period": "2026-01-01",
            "reference": "skl4x7qw2a",
        }
        data.update(changes)
        return data

    def test_pending_payments_do_not_reduce_the_balance(self):
        Payment.objects.create(
            lease=self.lease,
            amount=Decimal("10000"),
            paid_on=date(2026, 1, 6),
            period=date(2026, 1, 1),
            status=Payment.Status.PENDING,
        )
        expected, paid, balance = lease_balance(self.lease, date(2026, 1, 10))
        self.assertEqual(balance, Decimal("10000"))

    def test_mpesa_code_is_checked_and_uppercased(self):
        form = TenantPaymentForm(self.form_data())
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["reference"], "SKL4X7QW2A")
        bad = TenantPaymentForm(self.form_data(reference="12345"))
        self.assertFalse(bad.is_valid())
        self.assertIn("reference", bad.errors)

    def test_bank_payment_needs_a_bank(self):
        form = TenantPaymentForm(self.form_data(method="bank", reference="TRX998877"))
        self.assertFalse(form.is_valid())
        self.assertIn("bank_name", form.errors)

class PhoneTests(TestCase):
    def test_phone_numbers_are_normalised(self):
        self.assertEqual(normalize_phone("0712345678"), "254712345678")
        self.assertEqual(normalize_phone("+254712345678"), "254712345678")
        self.assertEqual(normalize_phone("712345678"), "254712345678")
        self.assertEqual(normalize_phone("0112345678"), "254112345678")
        with self.assertRaises(DarajaError):
            normalize_phone("12345")


@override_settings(MPESA_ENABLED=True, MPESA_CALLBACK_TOKEN="secret-token")
class StkCallbackTests(TestCase):
    def setUp(self):
        landlord = make_landlord()
        rental_property = Property.objects.create(landlord=landlord, name="G", address="x")
        unit = Unit.objects.create(
            rental_property=rental_property, unit_number="A1", monthly_rent=Decimal("5000")
        )
        user = User.objects.create_user(
            username="tenant",
            password="pass-12345",
            role=User.Role.TENANT,
            email="tenant@example.com",
        )
        tenant = Tenant.objects.create(user=user)
        self.lease = Lease.objects.create(
            tenant=tenant,
            unit=unit,
            start_date=date(2026, 1, 1),
            rent_amount=Decimal("5000"),
            due_day=5,
        )
        self.stk = MpesaRequest.objects.create(
            lease=self.lease,
            phone="254712345678",
            amount=Decimal("5000"),
            checkout_request_id="ws_CO_123",
        )

    def post_callback(self, token="secret-token", code=0, receipt="SKL4X7QW2A"):
        callback = {
            "MerchantRequestID": "m1",
            "CheckoutRequestID": "ws_CO_123",
            "ResultCode": code,
            "ResultDesc": "done",
        }
        if code == 0:
            callback["CallbackMetadata"] = {
                "Item": [
                    {"Name": "Amount", "Value": 5000},
                    {"Name": "MpesaReceiptNumber", "Value": receipt},
                    {"Name": "PhoneNumber", "Value": 254712345678},
                ]
            }
        return self.client.post(
            f"/pay/callback/{token}/",
            data=json.dumps({"Body": {"stkCallback": callback}}),
            content_type="application/json",
        )

    def test_successful_payment_is_recorded(self):
        response = self.post_callback()
        self.assertEqual(response.status_code, 200)
        payment = Payment.objects.get()
        self.assertEqual(payment.reference, "SKL4X7QW2A")
        self.assertEqual(payment.amount, Decimal("5000"))
        self.assertEqual(payment.status, Payment.Status.CONFIRMED)
        self.stk.refresh_from_db()
        self.assertEqual(self.stk.status, MpesaRequest.Status.SUCCESS)

    def test_a_repeated_callback_does_not_double_count(self):
        self.post_callback()
        self.post_callback()
        self.assertEqual(Payment.objects.count(), 1)

    def test_wrong_token_is_rejected(self):
        response = self.post_callback(token="wrong")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(Payment.objects.count(), 0)

    def test_cancelled_prompt_records_nothing(self):
        self.post_callback(code=1032)
        self.assertEqual(Payment.objects.count(), 0)
        self.stk.refresh_from_db()
        self.assertEqual(self.stk.status, MpesaRequest.Status.CANCELLED)