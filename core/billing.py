from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from .models import Payment


def months_due(lease, today=None):
    """How many monthly rent payments have fallen due on this lease so far."""
    today = today or timezone.localdate()
    end = lease.end_date if lease.end_date and lease.end_date < today else today
    year, month = lease.start_date.year, lease.start_date.month
    count = 0
    while True:
        due = date(year, month, lease.due_day)
        if due > end:
            break
        if due >= lease.start_date:
            count += 1
        month += 1
        if month > 12:
            month = 1
            year += 1
    return count


def lease_balance(lease, today=None):
    """Returns (expected, paid, balance). A positive balance means the tenant owes rent."""
    expected = lease.rent_amount * months_due(lease, today)
    paid = lease.payments.filter(status=Payment.Status.CONFIRMED).aggregate(total=Sum("amount"))["total"] or Decimal("0")
    return expected, paid, expected - paid

def next_due_date(lease, today=None):
    """The next rent due date after today, or None if the lease ends first."""
    today = today or timezone.localdate()
    base = max(today, lease.start_date - timedelta(days=1))
    year, month = base.year, base.month
    due = date(year, month, lease.due_day)
    if due <= base:
        month += 1
        if month > 12:
            month = 1
            year += 1
        due = date(year, month, lease.due_day)
    if lease.end_date and due > lease.end_date:
        return None
    return due