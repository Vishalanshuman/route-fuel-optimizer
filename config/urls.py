from django.urls import path
from planner.views import plan_route, health, home

urlpatterns = [
    path("", home, name="home"),
    path("health/", health, name="health"),
    path("api/v1/plan", plan_route),
    path("api/v1/plan/", plan_route, name="plan-route"),
]
