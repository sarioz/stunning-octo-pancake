from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.landing, name="landing"),
    path("signup/", views.signup, name="signup"),
    path("login/", auth_views.LoginView.as_view(template_name="login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("feed/", views.feed, name="feed"),
    path("solids/new/", views.new_solid, name="new_solid"),
    path("solids/<uuid:solid_id>/", views.solid_detail, name="solid_detail"),
    path("solids/<uuid:solid_id>/bids/", views.place_bid, name="place_bid"),
    path("bids/<uuid:bid_id>/choose/", views.choose_bid, name="choose_bid"),
]
