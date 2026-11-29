from datetime import timedelta

from django.core.mail import send_mail
from django.core.management.base import BaseCommand
from django.utils import timezone

from core.billing import lease_balance, next_due_date
from core.models import Lease, Notification


class Command(BaseCommand):
    help = "Email tenants whose rent is overdue or due soon."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="Show what would be sent, without sending."
        )
        parser.add_argument(
            "--upcoming-days", type=int, default=3, help="Remind this many days before rent is due."
        )
        parser.add_argument(
            "--cooldown-days",
            type=int,
            default=7,
            help="Do not repeat the same reminder within this many days.",
        )

    def handle(self, *args, **options):
        today = timezone.localdate()
        counts = {}
        leases = Lease.objects.filter(is_active=True).select_related(
            "tenant__user", "unit__rental_property"
        )
        for lease in leases:
            reminder = self.build_reminder(lease, today, options["upcoming_days"])
            if reminder is None:
                continue
            subject, body = reminder
            outcome = self.deliver(
                lease.tenant.user, subject, body, options["cooldown_days"], options["dry_run"]
            )
            counts[outcome] = counts.get(outcome, 0) + 1

        if counts:
            summary = ", ".join(f"{name}: {number}" for name, number in sorted(counts.items()))
        else:
            summary = "nothing to send"
        self.stdout.write(self.style.SUCCESS(f"Done. {summary}"))

    def build_reminder(self, lease, today, upcoming_days):
        user = lease.tenant.user
        name = user.first_name or user.username
        unit = lease.unit
        expected, paid, balance = lease_balance(lease, today)

        if balance > 0:
            subject = f"Rent overdue: {unit}"
            body = (
                f"Hello {name},\n\n"
                f"This is a reminder that your rent for {unit} is overdue. "
                f"You have paid KES {paid:,.2f} of the KES {expected:,.2f} due so far, "
                f"so KES {balance:,.2f} is outstanding.\n\n"
                f"Rent is KES {lease.rent_amount:,.2f} per month, due on day {lease.due_day} "
                f"of each month. Please pay as soon as you can. If you have already paid, "
                f"please let your landlord know.\n\n"
                f"SmartEstateHub"
            )
            return subject, body

        due = next_due_date(lease, today)
        if (
            due
            and (due - today).days <= upcoming_days
            and (paid - expected) < lease.rent_amount
        ):
            subject = f"Rent due soon: {unit}"
            body = (
                f"Hello {name},\n\n"
                f"A reminder that your rent of KES {lease.rent_amount:,.2f} for {unit} "
                f"is due on {due:%d %B %Y}.\n\n"
                f"Thank you,\nSmartEstateHub"
            )
            return subject, body
        return None

    def deliver(self, user, subject, body, cooldown_days, dry_run):
        if not user.email:
            return "skipped_no_email"

        since = timezone.now() - timedelta(days=cooldown_days)
        if Notification.objects.filter(
            recipient=user, subject=subject, created_at__gte=since
        ).exists():
            return "skipped_recent"

        if dry_run:
            self.stdout.write(f"[dry run] would email {user.email}: {subject}")
            return "would_send"

        notification = Notification.objects.create(
            recipient=user,
            channel=Notification.Channel.EMAIL,
            subject=subject,
            message=body,
        )
        try:
            send_mail(subject, body, None, [user.email])
            notification.status = Notification.Status.SENT
            notification.sent_at = timezone.now()
            outcome = "sent"
        except Exception as error:
            notification.status = Notification.Status.FAILED
            self.stderr.write(f"Could not email {user.email}: {error}")
            outcome = "failed"
        notification.save()
        return outcome