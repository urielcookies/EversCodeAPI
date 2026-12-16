from sqladmin import ModelView

from apps.eversvoz.models import EversVozArchivedUser, EversVozUsage


class EversVozUsageAdmin(ModelView, model=EversVozUsage):
    # Rows are tied to a Clerk account, so they are made by signing up and removed by deleting the account
    can_create = False
    can_delete = False
    column_list = [
        EversVozUsage.email,
        EversVozUsage.tier_type,
        EversVozUsage.monthly_request_count,
        EversVozUsage.total_request_count,
        EversVozUsage.reset_monthly_requests_date,
        EversVozUsage.updated_at,
    ]
    column_searchable_list = [EversVozUsage.email]
    column_default_sort = [(EversVozUsage.updated_at, True)]
    name = "EversVoz User"
    name_plural = "EversVoz Users"
    icon = "fa-solid fa-microphone"


class EversVozArchivedUserAdmin(ModelView, model=EversVozArchivedUser):
    can_create = False
    can_edit = False
    column_list = [
        EversVozArchivedUser.email,
        EversVozArchivedUser.tier_type,
        EversVozArchivedUser.monthly_request_count,
        EversVozArchivedUser.total_request_count,
        EversVozArchivedUser.created_at,
    ]
    column_searchable_list = [EversVozArchivedUser.email]
    column_default_sort = [(EversVozArchivedUser.created_at, True)]
    name = "EversVoz Archived User"
    name_plural = "EversVoz Archived Users"
    icon = "fa-solid fa-box-archive"
