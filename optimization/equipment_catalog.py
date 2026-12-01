"""Sourced special-equipment references, not inputs to the dry packing solver."""

ISO_SIZE_TYPE_SOURCE_URL = "https://www.bic-code.org/size-type-code/"
_CARRIER_BASE = "https://www.hapag-lloyd.com/en/services-information/cargo-fleet/container/"

REFERENCE_EQUIPMENT = (
    {
        "name": "20 ft open top",
        "iso_code": "22U1",
        "nominal_exterior": "20 ft × 8 ft × 8 ft 6 in (L × W × H)",
        "measurements": (
            ("Inside (L × W × H)", "5,895 × 2,350 × 2,340 mm"),
            ("End-door opening (W × H)", "2,338 × 2,280 mm"),
            ("Roof opening (L × W)", "5,338 × 2,230 mm"),
        ),
        "max_payload_kg": "30,050",
        "notice": "The roof opening is smaller than the interior footprint. Top loading, lifting clearance, and over-height acceptance are not modeled.",
        "source_url": _CARRIER_BASE + "20-open-top.html",
    },
    {
        "name": "40 ft high cube reefer",
        "iso_code": "45R1",
        "nominal_exterior": "40 ft × 8 ft × 9 ft 6 in (L × W × H)",
        "measurements": (
            ("Inside (L × W × H)", "11,599 × 2,290 × 2,425 mm"),
            ("End-door opening (W × H)", "2,290 × 2,557 mm"),
        ),
        "max_payload_kg": "29,580",
        "notice": "The carrier lists 2,425 mm of internal height versus a 2,557 mm door opening. The door height does not determine usable cargo height. Verify the assigned unit’s load line and airflow requirements separately.",
        "source_url": _CARRIER_BASE + "40-reefer-high-cube.html",
    },
    {
        "name": "40 ft high cube collapsible flat rack",
        "iso_code": "45P3",
        "nominal_exterior": "40 ft × 8 ft × 9 ft 6 in (L × W × H, ends upright)",
        "measurements": (
            ("Minimum length / deck width", "11,652 / 2,347 mm"),
            ("Minimum width / carrier-listed height / base height", "2,245 / 2,265 / 648 mm"),
        ),
        "max_payload_kg": "49,100",
        "notice": "An open deck has no enclosed interior or end-door clearance. Support points, load distribution, overhang, and securing require carrier review. The listed payload is not an allowable load at every deck location.",
        "source_url": _CARRIER_BASE + "40-flatrack-high-cube.html",
    },
)
