from django.urls import path
from . import views

app_name = "data_exchange"

urlpatterns = [
    # ── export ──
    path("export/<str:resource_key>/", views.export_view, name="export"),
    path("export/download/<str:token>/", views.export_download, name="export_download"),

    # ── import: page + steps ──
    path("import/page/<str:resource_key>/", views.import_page, name="import_page"),
    path("import/<str:resource_key>/upload/", views.import_upload, name="import_upload"),
    path("import/batch/<uuid:batch_id>/", views.import_mapping, name="import_mapping"),
    path("import/batch/<uuid:batch_id>/test/", views.import_test, name="import_test"),
    path("import/batch/<uuid:batch_id>/execute/", views.import_execute, name="import_execute"),
    path("import/batch/<uuid:batch_id>/cancel/", views.import_cancel, name="import_cancel"),

    # ── import: staged data review / editing ──
    path("import/batch/<uuid:batch_id>/lines/<int:line_id>/<str:action>/",
         views.import_line, name="import_line"),
    path("import/batch/<uuid:batch_id>/exclude-errors/",
         views.import_exclude_errors, name="import_exclude_errors"),
    path("import/batch/<uuid:batch_id>/errors.csv",
         views.import_errors_csv, name="import_errors_csv"),
]


