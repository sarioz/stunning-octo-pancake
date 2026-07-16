from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.landing, name="landing"),
    path("signup/", views.signup, name="signup"),
    path("login/", views.LoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("feed/", views.feed, name="feed"),
    path("places/search", views.places_search, name="places_search"),
    path("me/solids/", views.my_solids, name="my_solids"),
    path("me/profile/edit/", views.edit_profile, name="edit_profile"),
    path("me/account/", views.account, name="account"),
    path("me/password/", views.change_password, name="change_password"),
    path("me/deactivate/", views.deactivate_account, name="deactivate_account"),
    path("me/logout-everywhere/", views.logout_everywhere, name="logout_everywhere"),
    path("me/blocks/", views.blocks, name="blocks"),
    path("users/<uuid:user_id>/", views.profile, name="profile"),
    path("users/<uuid:user_id>/block/", views.block_user, name="block_user"),
    path("users/<uuid:user_id>/unblock/", views.unblock_user, name="unblock_user"),
    path("users/<uuid:user_id>/report/", views.report_user, name="report_user"),
    path("solids/new/", views.new_solid, name="new_solid"),
    path("solids/<uuid:solid_id>/", views.solid_detail, name="solid_detail"),
    path("solids/<uuid:solid_id>/bids/", views.place_bid, name="place_bid"),
    path("bids/<uuid:bid_id>/choose/", views.choose_bid, name="choose_bid"),
    path("solids/<uuid:solid_id>/resolve/", views.resolve_solid, name="resolve_solid"),
    path("solids/<uuid:solid_id>/withdraw/", views.withdraw_solid, name="withdraw_solid"),
    path("solids/<uuid:solid_id>/reopen/", views.reopen_solid, name="reopen_solid"),
    path("solids/<uuid:solid_id>/extend/", views.extend_solid, name="extend_solid"),
    path("solids/<uuid:solid_id>/report/", views.report_solid, name="report_solid"),
    path("bids/<uuid:bid_id>/withdraw/", views.withdraw_bid, name="withdraw_bid"),
    path("bids/<uuid:bid_id>/report/", views.report_bid, name="report_bid"),
    path("messages/<uuid:message_id>/report/", views.report_message, name="report_message"),
    path("me/notifications/", views.notifications, name="notifications"),
    path(
        "me/notifications/unread.json",
        views.notifications_unread_count,
        name="notifications_unread_count",
    ),
    path("conversations/", views.inbox, name="inbox"),
    path("conversations/<uuid:conversation_id>/", views.conversation_detail, name="conversation"),
    path(
        "conversations/<uuid:conversation_id>/messages.json",
        views.messages_feed,
        name="messages_feed",
    ),
    path(
        "conversations/<uuid:conversation_id>/messages/",
        views.post_message,
        name="post_message",
    ),
    path(
        "conversations/<uuid:conversation_id>/share-location/",
        views.share_location,
        name="share_location",
    ),
]
