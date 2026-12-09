"""Root conftest for pytest-django."""
import django
from django.conf import settings


def pytest_configure():
    settings.DJANGO_SETTINGS_MODULE = "floodnow.settings"
    django.setup()
