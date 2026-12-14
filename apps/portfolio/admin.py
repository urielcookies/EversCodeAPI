from sqladmin import ModelView

from apps.portfolio.models import ContactSubmission


class ContactSubmissionAdmin(ModelView, model=ContactSubmission):
    # Messages are a record of what visitors sent, so they can be read or deleted but not changed
    can_create = False
    can_edit = False
    column_list = [
        ContactSubmission.created_at,
        ContactSubmission.name,
        ContactSubmission.email,
        ContactSubmission.phone,
        ContactSubmission.message,
    ]
    column_searchable_list = [ContactSubmission.name, ContactSubmission.email]
    column_default_sort = [(ContactSubmission.created_at, True)]
    name = "Contact Message"
    name_plural = "Contact Messages"
    icon = "fa-solid fa-envelope"
