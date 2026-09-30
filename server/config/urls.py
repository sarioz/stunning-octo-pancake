from django.contrib import admin
from django.http import HttpResponsePermanentRedirect
from django.templatetags.static import static
from django.urls import include, path


def favicon_ico(request):
    # Resolved per request, not at import: in production the static URL is a hashed manifest
    # entry, and looking it up at URLconf import could fail before the manifest is loaded.
    return HttpResponsePermanentRedirect(static("favicon-32.png"))


urlpatterns = [
    # Browsers request /favicon.ico on pages without icon links (e.g. the admin).
    path("favicon.ico", favicon_ico),
    path("admin/", admin.site.urls),
    path("", include("core.urls")),
]
