"""URL map for the production-safe stateless cargo demonstration."""

from django.urls import path

from optimization import benchmark_views, mvp_views, multi_views
from optimization.vessel_directory import name_directory

urlpatterns = [
    path("benchmark/", benchmark_views.index, name="packing-benchmark"),
    path("multi/", multi_views.index, name="multi-plan"),
    path("multi/fx-reference/", multi_views.ecb_reference, name="multi-ecb-reference"),
    path("multi/export/json/", multi_views.export_json, name="multi-export-json"),
    path("multi/export/csv/", multi_views.export_csv, name="multi-export-csv"),
    path("multi/export/quotes/", multi_views.export_quotes, name="multi-export-quotes"),
    path("", mvp_views.index, name="upload"),
    path("template.csv", mvp_views.demo_csv, name="cargo-template"),
    path("layout/validate/", mvp_views.validate_layout, name="validate-layout"),
    path("export/csv/", mvp_views.export_csv, name="export-csv"),
    path("export/json/", mvp_views.export_json, name="export-json"),
    path("export/quotes/", mvp_views.export_quotes, name="export-quotes"),
    path("vessels/embed/", mvp_views.vesselfinder_embed, name="vesselfinder-embed"),
    path("vessels/name-directory/", name_directory, name="vessel-name-directory"),
    path("vessels/search/", mvp_views.vessel_search, name="vessel-search"),
    path("vessels/detail/", mvp_views.vessel_detail, name="vessel-detail"),
    path("weather/", mvp_views.marine_forecast, name="marine-forecast"),
    path("healthz", mvp_views.healthz, name="healthz"),
]
