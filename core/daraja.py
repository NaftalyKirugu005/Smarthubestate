import base64
import re

import requests
from django.conf import settings
from django.utils import timezone

BASE_URLS = {
    "sandbox": "https://sandbox.safaricom.co.ke",
    "production": "https://api.safaricom.co.ke",
}


class DarajaError(Exception):
    """Something went wrong talking to M-Pesa. The message is safe to show to a tenant."""


def _base_url():
    return BASE_URLS.get(settings.MPESA_ENV, BASE_URLS["sandbox"])


def normalize_phone(raw):
    """Turn 0712345678, +254712345678 or 712345678 into 254712345678."""
    digits = re.sub(r"\D", "", str(raw))
    if len(digits) == 9:
        digits = "254" + digits
    elif len(digits) == 10 and digits.startswith("0"):
        digits = "254" + digits[1:]
    if not re.fullmatch(r"254[17]\d{8}", digits):
        raise DarajaError("Enter a valid Safaricom number, for example 0712345678.")
    return digits


def get_token():
    try:
        response = requests.get(
            f"{_base_url()}/oauth/v1/generate",
            params={"grant_type": "client_credentials"},
            auth=(settings.MPESA_CONSUMER_KEY, settings.MPESA_CONSUMER_SECRET),
            timeout=20,
        )
        response.raise_for_status()
        return response.json()["access_token"]
    except (requests.RequestException, KeyError, ValueError):
        raise DarajaError("Could not connect to M-Pesa. Please try again in a moment.")


def stk_push(phone, amount, account_reference, description, callback_url):
    """Ask M-Pesa to send a PIN prompt to the phone. Returns Safaricom's response."""
    timestamp = timezone.localtime().strftime("%Y%m%d%H%M%S")
    password = base64.b64encode(
        f"{settings.MPESA_SHORTCODE}{settings.MPESA_PASSKEY}{timestamp}".encode()
    ).decode()
    payload = {
        "BusinessShortCode": settings.MPESA_SHORTCODE,
        "Password": password,
        "Timestamp": timestamp,
        "TransactionType": settings.MPESA_TRANSACTION_TYPE,
        "Amount": int(amount),
        "PartyA": phone,
        "PartyB": settings.MPESA_PARTYB or settings.MPESA_SHORTCODE,
        "PhoneNumber": phone,
        "CallBackURL": callback_url,
        "AccountReference": str(account_reference)[:12],
        "TransactionDesc": str(description)[:13],
    }
    token = get_token()
    try:
        response = requests.post(
            f"{_base_url()}/mpesa/stkpush/v1/processrequest",
            json=payload,
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
        )
        data = response.json()
    except (requests.RequestException, ValueError):
        raise DarajaError("Could not reach M-Pesa. Please try again in a moment.")
    if response.status_code != 200 or str(data.get("ResponseCode")) != "0":
        raise DarajaError(
            data.get("errorMessage") or data.get("CustomerMessage") or "M-Pesa could not start the payment."
        )
    return data