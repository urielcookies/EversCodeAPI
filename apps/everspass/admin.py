from sqladmin import ModelView

from apps.everspass.models import Photo, PhotoSession, ProblemReport


class EversPassSessionAdmin(ModelView, model=PhotoSession):
    # Read only: changing or deleting here would skip the files in storage
    can_create = False
    can_edit = False
    can_delete = False
    column_list = [
        PhotoSession.created_at,
        PhotoSession.name,
        PhotoSession.total_photos,
        PhotoSession.total_photos_bytes,
        PhotoSession.expires_at,
    ]
    column_searchable_list = [PhotoSession.id, PhotoSession.name, PhotoSession.device_id]
    column_default_sort = [(PhotoSession.created_at, True)]
    name = "EversPass Session"
    name_plural = "EversPass Sessions"
    icon = "fa-solid fa-images"


class EversPassPhotoAdmin(ModelView, model=Photo):
    can_create = False
    can_edit = False
    can_delete = False
    column_list = [Photo.created_at, Photo.original_filename, Photo.media_type, Photo.size, Photo.likes, Photo.session_id]
    column_searchable_list = [Photo.original_filename, Photo.session_id]
    column_default_sort = [(Photo.created_at, True)]
    name = "EversPass Photo"
    name_plural = "EversPass Photos"
    icon = "fa-solid fa-image"


class EversPassReportAdmin(ModelView, model=ProblemReport):
    # Reports are a record of what people sent, so they can be read or deleted but not changed
    can_create = False
    can_edit = False
    column_list = [ProblemReport.created_at, ProblemReport.area, ProblemReport.kind, ProblemReport.often, ProblemReport.message, ProblemReport.email]
    column_details_exclude_list = [ProblemReport.address_hash, ProblemReport.browser_hash]
    column_searchable_list = [ProblemReport.message, ProblemReport.email]
    column_default_sort = [(ProblemReport.created_at, True)]
    name = "EversPass Problem Report"
    name_plural = "EversPass Problem Reports"
    icon = "fa-solid fa-bug"
