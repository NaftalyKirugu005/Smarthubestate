import logging

from django.conf import settings
from django.core.mail import send_mail
from django.urls import reverse
from django.utils import timezone

from .billing import lease_balance
from .models import Notification

logger = logging.getLogger(__name__)


def send_sms(phone, text):
    """Send a text message through Africa's Talking."""
    import africastalking

    africastalking.initialize(settings.AT_USERNAME, settings.AT_API_KEY)
    africastalking.SMS.send(text, [phone], settings.AT_SENDER_ID or None)


def _deliver(user, channel, subject, body, send):
    """Log a message, try to send it, and record the outcome. Never raises."""
    notification = Notification.objects.create(
        recipient=user, channel=channel, subject=subject, message=body
    )
    try:
        send()
        notification.status = Notification.Status.SENT
        notification.sent_at = timezone.now()
    except Exception:
        logger.exception("Could not send %s notification to %s", channel, user)
        notification.status = Notification.Status.FAILED
    notification.save()
    return notification


def notify(user, subject, message, sms_text=None):
    """Email a user, and text them too when SMS is switched on."""
    results = []
    if user.email:
        results.append(
            _deliver(
                user,
                Notification.Channel.EMAIL,
                subject,
                message,
                lambda: send_mail(subject, message, None, [user.email]),
            )
        )
    if sms_text and settings.SMS_ENABLED and user.phone:
        results.append(
            _deliver(
                user,
                Notification.Channel.SMS,
                subject,
                sms_text,
                lambda: send_sms(user.phone, sms_text),
            )
        )
    return results


def _link(request, name, *args):
    return request.build_absolute_uri(reverse(name, args=args))


def _request_people(item):
    """The landlord, caretaker and assignee connected to a maintenance request."""
    rental_property = item.unit.rental_property
    people = {rental_property.landlord.pk: rental_property.landlord}
    if rental_property.caretaker:
        people[rental_property.caretaker.pk] = rental_property.caretaker
    if item.assigned_to:
        people[item.assigned_to.pk] = item.assigned_to
    return list(people.values())


def notify_request_created(request, item):
    link = _link(request, "maintenance_detail", item.pk)
    subject = f"New maintenance request: {item.title}"
    body = (
        f"{item.tenant} reported a problem in {item.unit}.\n\n"
        f"Priority: {item.get_priority_display()}\n\n"
        f"{item.description}\n\n"
        f"Open it here: {link}"
    )
    sms = f"SmartEstateHub: new {item.get_priority_display().lower()} request in {item.unit}: {item.title}"
    for person in _request_people(item):
        notify(person, subject, body, sms_text=sms[:160])


def notify_request_updated(request, item, old_status, old_assignee_id):
    link = _link(request, "maintenance_detail", item.pk)
    if item.status != old_status:
        subject = f"Update on your request: {item.title}"
        body = (
            f"The status of your request for {item.unit} is now {item.get_status_display()}.\n\n"
            f"See the details: {link}"
        )
        sms = f'SmartEstateHub: your request "{item.title}" is now {item.get_status_display()}.'
        notify(item.tenant.user, subject, body, sms_text=sms[:160])
    if item.assigned_to_id and item.assigned_to_id != old_assignee_id:
        subject = f"Assigned to you: {item.title}"
        body = (
            f"A maintenance request for {item.unit} has been assigned to you.\n\n"
            f"Priority: {item.get_priority_display()}\n\n"
            f"{item.description}\n\n"
            f"Open it here: {link}"
        )
        sms = f"SmartEstateHub: request assigned to you in {item.unit}: {item.title}"
        notify(item.assigned_to, subject, body, sms_text=sms[:160])


def notify_comment(request, item, comment):
    link = _link(request, "maintenance_detail", item.pk)
    author = comment.author.get_full_name() or comment.author.username
    subject = f"New comment on: {item.title}"
    body = (
        f"{author} commented on the request for {item.unit}:\n\n"
        f"{comment.body}\n\n"
        f"Open it here: {link}"
    )
    seen = set()
    for person in _request_people(item) + [item.tenant.user]:
        if person.pk == comment.author_id or person.pk in seen:
            continue
        seen.add(person.pk)
        notify(person, subject, body)


def send_payment_receipt(request, payment):
    lease = payment.lease
    user = lease.tenant.user
    expected, paid, balance = lease_balance(lease)
    if balance > 0:
        standing = f"Outstanding balance: KES {balance:,.2f}."
    else:
        standing = "Your rent is up to date."
    reference = f"Reference: {payment.reference}\n" if payment.reference else ""
    subject = f"Payment received: KES {payment.amount:,.2f}"
    body = (
        f"Hello {user.first_name or user.username},\n\n"
        f"We have recorded your payment.\n\n"
        f"Amount: KES {payment.amount:,.2f}\n"
        f"For: {payment.period:%B %Y}\n"
        f"Method: {payment.get_method_display()}\n"
        f"{reference}"
        f"Date paid: {payment.paid_on:%d %B %Y}\n"
        f"Unit: {lease.unit}\n\n"
        f"{standing}\n\n"
        f"SmartEstateHub"
    )
    sms = f"SmartEstateHub: received KES {payment.amount:,.0f} for {payment.period:%b %Y}. {standing}"
    notify(user, subject, body, sms_text=sms[:160])


def send_welcome(request, user):
    link = request.build_absolute_uri(reverse("login"))
    subject = "Your SmartEstateHub account"
    body = (
        f"Hello {user.first_name or user.username},\n\n"
        f"An account has been created for you on SmartEstateHub.\n\n"
        f"Username: {user.username}\n"
        f"Log in at: {link}\n\n"
        f"Your landlord will give you your temporary password. "
        f"You will be asked to choose your own when you first log in.\n\n"
        f"SmartEstateHub"
    )
    notify(user, subject, body)

def notify_payment_submitted(request, payment):
    lease = payment.lease
    landlord = lease.unit.rental_property.landlord
    link = _link(request, "payment_list")
    subject = f"Payment to confirm: KES {payment.amount:,.2f} from {lease.tenant}"
    body = (
        f"{lease.tenant} says they paid KES {payment.amount:,.2f} for {lease.unit} "
        f"({payment.period:%B %Y}) by {payment.get_method_display()}.\n\n"
        f"Reference: {payment.reference}\n"
        f"Date paid: {payment.paid_on:%d %B %Y}\n\n"
        f"Check it against your M-Pesa or bank statement, then confirm or reject it here: {link}"
    )
    sms = f"SmartEstateHub: {lease.tenant} reports paying KES {payment.amount:,.0f} for {lease.unit}. Please confirm."
    notify(landlord, subject, body, sms_text=sms[:160])


def notify_payment_rejected(request, payment):
    lease = payment.lease
    user = lease.tenant.user
    subject = "Your payment could not be confirmed"
    body = (
        f"Hello {user.first_name or user.username},\n\n"
        f"Your landlord could not confirm your payment of KES {payment.amount:,.2f} "
        f"(reference {payment.reference}) for {lease.unit}.\n\n"
        f"If you think this is a mistake, please contact your landlord or send the details again.\n\n"
        f"SmartEstateHub"
    )
    notify(user, subject, body)