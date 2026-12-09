"""Dashboard views including authentication."""
from __future__ import annotations

from django.contrib.auth import login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, UserCreationForm
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST


@login_required
def index(request: HttpRequest) -> HttpResponse:
    """Main flood dashboard view (requires authentication)."""
    return render(request, "dashboard/index.html")


def login_view(request: HttpRequest) -> HttpResponse:
    """Render and handle user sign-in."""
    if request.user.is_authenticated:
        return redirect("dashboard:index")

    form = AuthenticationForm(request, data=request.POST or None)
    if request.method == "POST" and form.is_valid():
        login(request, form.get_user())
        next_url = request.GET.get("next") or request.POST.get("next") or "/"
        return redirect(next_url)

    return render(
        request,
        "dashboard/login.html",
        {"form": form, "next": request.GET.get("next", "")},
    )


def register_view(request: HttpRequest) -> HttpResponse:
    """Render and handle new operator registration."""
    if request.user.is_authenticated:
        return redirect("dashboard:index")

    form = UserCreationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        login(request, user)
        return redirect("dashboard:index")

    return render(request, "dashboard/register.html", {"form": form})


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    """Sign out the current user and redirect to login."""
    logout(request)
    return redirect("dashboard:login")
