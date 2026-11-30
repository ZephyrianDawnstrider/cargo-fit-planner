"""Read-only demo: no submitted manifests or outbound requests."""
from django.shortcuts import render
from django.views.decorators.http import require_safe

from .benchmark import fixed_examples


@require_safe
def index(request):
    return render(request, "optimization/benchmark.html", {"examples": fixed_examples()})
