from django.db.models import Q

from .models import User


def caretakers_of(landlord):
    """Caretakers this landlord created, or who look after one of their properties."""
    return (
        User.objects.filter(role=User.Role.CARETAKER)
        .filter(Q(created_by=landlord) | Q(managed_properties__landlord=landlord))
        .distinct()
        .order_by("first_name", "username")
    )