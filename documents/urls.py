from django.urls import path

from . import views

app_name = "documents"

urlpatterns = [
    path("shared/<str:token>/", views.shared_pdf, name="shared_pdf"),
    path("<slug:source>/<int:pk>/share/", views.share_link, name="share_link"),
    path("<slug:source>/<int:pk>/", views.generate_pdf, name="generate_pdf"),
]