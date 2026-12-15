from sqladmin import ModelView

from apps.rg_construction.models import QuoteRequest


class QuoteRequestAdmin(ModelView, model=QuoteRequest):
    # Requests are a record of what visitors sent, so they can be read or deleted but not changed
    can_create = False
    can_edit = False
    column_list = [
        QuoteRequest.created_at,
        QuoteRequest.name,
        QuoteRequest.phone,
        QuoteRequest.email,
        QuoteRequest.city,
        QuoteRequest.service,
        QuoteRequest.message,
    ]
    column_searchable_list = [QuoteRequest.name, QuoteRequest.email, QuoteRequest.phone]
    column_default_sort = [(QuoteRequest.created_at, True)]
    name = "RG Quote Request"
    name_plural = "RG Quote Requests"
    icon = "fa-solid fa-helmet-safety"
