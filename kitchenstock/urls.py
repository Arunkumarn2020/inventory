from django.contrib.auth.views import LogoutView
from django.urls import path

from inventory import views


urlpatterns = [
    path("", views.inventory, name="inventory"),
    path("manage/", views.manager_inventory, name="manager-inventory"),
    path("login/", views.OwnerLoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("api/public/day/", views.public_day_data, name="public-day-data"),
    path("api/day/", views.day_data, name="day-data"),
    path("api/day/<str:date>/workbook/", views.load_idly_workbook, name="load-idly-workbook"),
    path("api/day/<str:date>/quantities/", views.save_quantities, name="save-quantities"),
    path("api/day/<str:date>/shift/", views.save_shift, name="save-shift"),
    path("api/day/<str:date>/items/", views.save_item, name="add-item"),
    path("api/day/<str:date>/items/<str:code>/", views.save_item, name="save-item"),
    path("api/day/<str:date>/items/<str:code>/remove/", views.remove_item, name="remove-item"),
]
