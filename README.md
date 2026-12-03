# Cargo Fit Planner

**Plan which cargo goes into each dry container and see what did not fit.** Start with a small synthetic shipment for the demo; no customer data is needed.

[Open the planner](https://cargo-fit-planner.onrender.com/) · [Multiple containers](https://cargo-fit-planner.onrender.com/multi/) · [Packing benchmark](https://cargo-fit-planner.onrender.com/benchmark/)

[![Watch the Cargo Fit Planner demo](https://raw.githubusercontent.com/ZephyrianDawnstrider/ZephyrianDawnstrider/main/assets/portfolio/demos/cargo-fit.jpg)](https://zephyriandawnstrider.github.io/turbofan-life-explorer/demos/#cargo-fit)

## Try it in a minute

1. Open the planner, select **Load sample cargo (new tab)**, then select **Pack cargo** there. Your original tab and draft stay intact.
2. Inspect the 3D layout and leftover list. Export CSV or JSON to inspect the placements.
3. Open **Packing benchmark** for the comparison. On the multi-container planner, **Try packing more units** runs an optional, bounded second attempt.

## Multi-container stuffing targets

Open **Advanced Options** to set independent per-container minimums for volume and payload (95% each by default). Volume starts with the published/measured internal volume less 3% shape loss. Weight starts with the configured net cargo payload. Independently for each, choose a reserve percentage (0% by default) or an absolute maximum in m³ or kg. A percentage applies to that box's remaining volume or net payload, respectively; an absolute maximum never raises a smaller box's original cap. Configured net cargo payload is not a verified route or axle limit.

Packing stops adding cargo to a box before either adjusted cap. A box must meet both utilization minimums on the adjusted capacities to count as stuffed. A geometric layout below either minimum is provisional. Its units remain waiting; quote exports exclude them and the full status exports identify them explicitly. When a box misses a target and has eligible leftovers, the planner tries one alternative without its first placed unit, within the same search budget. It only keeps that alternative if both targets are met and leaves the skipped cargo waiting or eligible for a later box. Automatic mode prioritizes qualifying cargo among the equipment schedules tested; it does not try every item grouping. Meeting both targets does not establish real loading feasibility or dispatch approval.

## Equipment and commodity references

The selected-container sketch updates before packing; submitted placements remain tied to the equipment used for that result. [ISO 668](https://www.iso.org/standard/76912.html) describes external classification and ratings; [BIC’s size/type guide](https://www.bic-code.org/size-type-code/) explains the ISO 6346 codes. The reefer, open top and flat rack in the equipment reference are carrier-specific examples, not supported packing modes.

Optional item `hs_code` records a declared [six-digit international HS classification](https://www.wcoomd.org/en/topics/nomenclature/overview/harmonized_system_faq.aspx) as text. Import the CSV column as text in spreadsheets so leading zeros survive. Cargo Fit checks only the format, not the classification, a national tariff extension, or shipping permission. Dangerous goods and temperature-controlled cargo still require separate review.

## What the benchmark shows

On the synthetic wide-crate manifest, the second attempt packed **10 instead of 9 crates in the same two 20-ft containers**. Using that alternative packing order by default would have made one other fixture worse and tied on the third. The planner checks the trial and only keeps it when it places more units under the same container limit. This is a repeatable example, not a forecast of real-world savings.

**Scope.** Cargo Fit checks the proposed layout: dimensions, doorway fit for each item, overlap, payload and declared stacking constraints. The multi-container view reports kg and m³ used and remaining. The multi-container planner may suggest a loading order for unchanged floor layouts using bounded simulated paths. It does not verify real loading, forklift access, floor point loads, securing, or minimum shipping cost. Treat the export as a planning preview, not instructions for a loading crew.

## Reproduce the packing benchmark

[Open the benchmark](https://cargo-fit-planner.onrender.com/benchmark/) from the planner's **See packing benchmark** link, or run `python -m optimization.benchmark` for dimensions, counts, search checks and a local single-sample packing time. Three deliberately contrasting synthetic fixtures compare volume-first and footprint-first order under the same two-container cap and per-method search budget. The existing validator rechecks each method's output. The examples demonstrate why the trial is not a global replacement: it wins one case, loses one, and ties one. Runtime is environment-dependent; candidate checks describe work rather than milliseconds. No user data, model/API, dispatch approval or global optimality claim.

## Additional workflows and release background

The November 17 production release through PR11 was commit `922dc96636ee08021224a76b40a62874cb23c733` on the existing Free service. It includes orbitable translucent-container geometry, validated manual moves, customer quotas/regions, measured allowances, declared rated stacking, explicit DG/temperature holds, and identity-only Wikidata name lookup with an external VesselFinder link. It does not provide live AIS positions or operational safety approval. PR11 was verified with 232 Python tests, two Node suites, and real multi-name browser checks. Older dated deployment and test counts below are historical, not current readiness claims.

The main entry path is manual row editing with add/remove controls and an explicit Excel TSV paste panel. Select mm, cm, or m for dimension entry; values convert exactly to whole millimetres, and unsupported precision is reported instead of rounded. Weights remain in kilograms at 0.001 kg precision. Sample cargo loads directly into editable rows. The CSV template, file import, and advanced CSV editor remain available; CSV can be loaded into manual rows only after its structure and flags are safe to represent. Exports remain tied to the exact submitted manifest, so later edits require repacking. The default 3D camera fits the loaded cargo and labels its cropped-floor view; a control shows the complete container without changing placements or coordinates.

Repository: [ZephyrianDawnstrider/cargo-fit-planner](https://github.com/ZephyrianDawnstrider/cargo-fit-planner).

## Run locally

Use Python 3.12 or newer. From the repository root:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-demo.txt
.\run_demo.ps1
```

Open `http://127.0.0.1:8762/`, select **Load sample cargo**, then **Pack cargo**. Download the CSV template from the page. Demo settings replace the legacy SQL Server databases and routers with in-memory SQLite, disable file logging, and do not read or write the tracked runtime database. Use only synthetic data in this local demonstration. The original database-backed route remains at `/` with the default settings; the isolated demo settings use a separate URL map and do not enable that environment.

The packing result is a deterministic feasibility heuristic. It handles rectangular dimensions, doorway and container fit, overlap, example payload limits, fixed or yaw orientation, and separate floor-only and support-above constraints. `stackable=true` is permission only: a positive `max_supported_load_kg` and `stacking_rating_source` are also required before supporting another unit; `floor_only=true` requires its placement to start at floor level. Palletized dimensions and weight are gross outer-load-unit values including the pallet. Upright drum/roll cargo is only an axis-aligned bounding box; rolling, tipping, lashing, load strength, floor point loads, loading sequence/access, axle limits, and special handling are not modeled. Review the actual equipment plate and carrier documentation before operational use. Displayed weight and volume percentages are simple ratios against profile payload and internal volume; they do not predict fit.

CSV input is limited to 256 KiB in the demo route, 100 source rows, and 100 expanded units. Dimensions must convert to whole millimetres (1 mm resolution); weight accepts 0.001 kg increments. The original nine columns remain required. Optional columns are `load_unit_type` (`carton_crate`, `palletized`, `drum_roll`), `floor_only`, `is_dg`, `un_number`, `imdg_class`, `packing_group`, `max_supported_load_kg`, `stacking_rating_source`, `requires_temperature_control`, `temperature_min_c`, `temperature_max_c`, `handling_source`, and `dg_declaration_reference`. Present boolean columns require explicit values. Dangerous-goods rows are exported with their metadata and a manual-compliance hold; no segregation, stowage, acceptance, or transport approval is provided. The named profiles are example steel-container specifications from this [Maersk equipment PDF](https://www.maersk.com.cn/~/media_sc9/maersk/local-information/files/africa/madagascar/overview/container-type-and-sizes/dry-equipment-specifications.pdf) checked 2026-10-04. Actual dimensions and payload vary by unit and must be confirmed from the equipment plate or carrier documentation.

| Example profile | Inside L × W × H (mm) | Door W × H (mm) | Example payload |
| --- | --- | --- | ---: |
| 20 ft standard dry | 5,896 × 2,350 × 2,393 | 2,350 × 2,274 | 28,200 kg |
| 40 ft standard dry | 12,032 × 2,350 × 2,393 | 2,340 × 2,274 | 28,800 kg |
| 40 ft high-cube dry | 12,032 × 2,350 × 2,697 | 2,340 × 2,577 | 28,620 kg |

An entered custom profile is limited to a closed dry freight container, requires all inside/door/payload values plus a source kind and reference, and is always labeled `unverified_measured`. The equipment-family catalogue marks other container profiles as specification-only, road bodies as manual planning holds, and tank equipment as out of scope for box packing. It is a context list, not a selectable geometry database; see [Maersk family information](https://www.maersk.com/support/faqs/2024/07/01/types-and-sizes-of-containers), [Hapag-Lloyd type groups](https://www.hapag-lloyd.com/de/services-information/cargo-fleet/container/container-type-groups.html), and [KRONE products](https://www.krone-trailer.com/en/products/).

## Validation

```powershell
python manage.py check --settings=dcd_project.settings_demo
python manage.py test optimization.test_mvp_views optimization.test_packing optimization.test_tracking optimization.test_render_deploy --settings=dcd_project.settings_demo
```

This project remains stateless and has no application database or session history. The source was later released on the existing Render Free service; the latest release record and exact source SHA are listed below.

The included browser smoke script exercises manual rows, exact unit conversion, Excel paste, CSV loading/validation, placement and remaining-item details, SVG/table ID parity, row-to-box selection, cargo-fit/full-container camera modes, immutable CSV/JSON exports, and a mocked forecast UI response (no upstream request). It checks the initial desktop first fold and 375 px layout for document-level horizontal overflow, then writes initial, packed desktop, and mobile screenshots. It needs a local Playwright package and Chrome; provide an absolute desktop screenshot path, for example `node scripts/browser-smoke.cjs C:\\temp\\cargo-fit-planner-desktop.png`.

<details>
<summary>Earlier releases, AIS/forecast work, and deployment notes</summary>

## Marine forecast and AIS status — 2026-10-04

The optional marine form makes an on-demand request only for coordinates entered by the user; it does not identify a vessel or infer its location. Forecast values, requested coordinates, provider grid coordinates, model-valid time, retrieval time, and linked model attribution are displayed separately. Unknown measurements remain unknown. The upstream adapter uses a fixed HTTPS Open-Meteo Marine API endpoint, no credentials, no redirects or retries, a 64 KiB response cap, and a 5-second socket-inactivity timeout (not a strict wall-clock deadline). It uses a process-local 10-minute/32-coordinate cache, a 60-second interval between upstream requests, and a 200-attempt UTC-day budget. These bounds reset on process restart and across multiple workers; they are not a durable quota or service-level guarantee. The feature is for user-confirmed noncommercial educational use under the provider's current API terms. CC BY 4.0 attribution is a separate data-license requirement; attribution links appear with each forecast.

AIS has no active feed or positions. A future server-side integration would require a provider key and compliance with its then-current service and display terms. The UI links to [AISStream's documentation](https://aisstream.io/documentation/) for research context; no AIS connection or credential is configured.

## Historical release status — 2026-10-04

The existing `cargo-fit-planner` Render Free service is live from commit `e7120f2092abd3a061ed8061a595f566d82cbe79`. The optional noncommercial marine forecast switch is enabled for the user's confirmed educational portfolio use. The service remains a single stateless instance with no database, disk, or background service. This release does not establish a hard billing cap or promise uptime; see the dated delivery evidence for its bounded live checks and limitations.

## Render deployment path

`render.yaml` describes exactly one native Python web service on the Free plan, with automatic deploys disabled, no database, disk, worker, cron job, cache service, or other managed resource. It targets the confirmed Render workspace and remains separate from all existing services. A Free plan label is not a hard spending cap; public requests and outbound transfer can still have billing implications. The service should only run while the account remains under the explicitly confirmed free-only constraints and without paid upgrades or attached billing methods.

The Render build checkout contains the Git repository, but `scripts/build_render_runtime.py` stages an explicit allowlist into `.render-runtime`; the running process changes into that directory and sets `PYTHONPATH` to that directory only. The staged runtime contains only dedicated Render settings/URL/WSGI entry points, the stateless packer, view, bounded on-demand marine adapter, one template, and no database, legacy settings, routers, models, logs, history, caches, or unrelated files. The tracked SQLite database is not opened, copied into the runtime bundle, or served. Production settings have no installed apps or session middleware and use Django's deny-all dummy database backend. The `healthCheckPath` is `/healthz` and only returns a fixed `ok` response.

The isolated service requires `SECRET_KEY` (at least 50 characters) and Render's canonical `RENDER_EXTERNAL_HOSTNAME` (`*.onrender.com`); it fails closed when either is absent or invalid. `DEBUG` is false, host and CSRF origin are exact, HTTPS redirects and secure CSRF cookies are enabled, and logs go to stdout with query strings omitted. It runs one Gunicorn gthread worker with two threads, an eight-connection accept backlog, bounded request headers, and worker recycling. Compute requests have a process-wide burst of four and refill at one per ten seconds; one compute/export can run at a time, with concurrent work rejected using `503` and `Retry-After`. A raw request-body cap is 800 KiB to allow worst-case percent-encoding expansion; decoded CSV itself is capped at 256 KiB. Each pack expands at most 100 units and makes at most 100,000 global coordinate-candidate checks, retaining the prior 2,000-check per-orientation heuristic limit. This bounds deterministic work but does not promise a per-request deadline or availability under public traffic; rate state resets when the process restarts and public response traffic is not a zero-cost guarantee.

Render Free services can sleep when idle and use ephemeral storage. The application writes no user data to disk and stores no session/history, but cold starts and service availability still require live verification after an authorized deployment. No deployment, public health check, hosted browser walkthrough, billing setting, or account-level spend cap has been verified in this local readiness pass.

Local readiness checks (PowerShell; set the two synthetic environment values before running the production settings check):

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:SECRET_KEY = 'local-test-secret-value-at-least-50-characters-long-000000'
$env:RENDER_EXTERNAL_HOSTNAME = 'cargo-fit-planner.onrender.com'
python manage.py check --settings=dcd_project.settings_render
python manage.py test optimization.test_render_deploy --settings=dcd_project.settings_demo
python manage.py test optimization.test_mvp_views optimization.test_packing --settings=dcd_project.settings_demo
```

`render.yaml` and the allowlist builder are the reproducible native-Python Blueprint path. They do not configure persistent storage or invoke deployment themselves. See the current readiness evidence in `docs/evidence/render-free-readiness-2026-10-03.md`.

## Consolidation follow-up — 2026-11-17 (review branch, not deployed)

Cargo Fit Planner is the active application. The five former Streamlit variants are preserved as complete verified Git bundles on the `relic/legacy-stuffing-20261117` branch. LoadVerse / `3dloder` is also fully backed up privately, because its history contains shipment-item records whose synthetic provenance is unverified. No original repository has been deleted. Archives do not belong in the allowlisted deployed runtime.

The review branch adds:

- **Editable scoped freight quotes:** enter amount, currency, trip/tonne/m³ basis, exact equipment, origin/destination, validity/shipment dates, source and included/excluded charges. Missing/expired/mismatched quotes remain unpriced. Pricing is independent of geometric allocation and applies only to placed cargo. No live-market or universal average is fabricated. The packing JSON preserves the quote. Export freight CSV for one whole-load summary, including its scope and unpriced reason when applicable. The legacy cost columns in the item CSV are retained but blank, including on held cargo.
- **Cargo mass distribution:** a genuinely mass-weighted cargo-only centre, midpoint offsets and normalized position are exported. This assumes uniform density within each load unit; it excludes container/vehicle tare and is not axle-load, stability, strength, securing or dispatch certification. Zero placed mass gives unknown coordinates instead of a fictitious midpoint.
- **Vessel/port search and selection boundary:** accepts a ship name, IMO/MMSI, or port code and keeps vessel/port result types distinct. Selecting a result can show provider-attributed identity, position observation time/age/stale status, reported voyage/ETA and speed/course/draught. Missing data stays unknown. The map is opened explicitly and reflects the reported observation, not a refreshed live position. No photographer images are copied.

**Live vessel data is NOT connected.** The default returns a clear unavailable-provider response and makes no vessel request. A trusted server-side provider implementing `search(query, limit=20)` and `detail(identifier)` must first be licensed for directory lookup, position data and public display, and must implement bounded fixed-host transport, secure credentials and quota controls. Set `VESSEL_DATA_PROVIDER` only through reviewed application configuration, never arbitrary user input. MarineTraffic API access is separate from a website subscription; AISStream alone does not guarantee instant global name search or last-known position coverage. There is no scraper or simulated-live fallback.

An optional displayed position uses an [OpenStreetMap embedded map](https://wiki.openstreetmap.org/wiki/Export#Embeddable_HTML) only after clicking the map button; the button discloses that the reported coordinates will be sent to OpenStreetMap. Data attribution is displayed. Coordinates above 85° latitude remain in the detail card without this Mercator map. Vessel position does not establish container association. User-obtained ship identity and the provider's coverage/licensing govern what can be shown.

Validation: 106 backend/view/packing/provider-boundary tests pass with synthetic provider fixtures and no live vessel calls. Rendered JavaScript syntax and Django checks pass. Real-browser interaction and live provider/deployment verification remain outstanding because browser access and Render reauthentication are blocked in the current environment. Do not represent this review branch as deployed or as globally available vessel tracking.

Vessel boundary safeguards: one in-flight request, two-second minimum between uncached provider calls, 60-second/32-key cache and 200 upstream attempts per UTC day, all per process. State resets on restart or additional workers, so this is not a durable billing cap. Displayed observation age updates every 30 seconds without polling the provider; the position itself is never silently extrapolated. Optional reported departure, flag and navigation status remain unknown when absent. Current IMO identities require seven digits; future scheme extensions will need a reviewed update. Provider attribution links use public origins rather than request paths/query strings.

Optional VesselFinder widget: the reviewed branch includes a **disabled-by-default**, user-click-only official map for a known IMO/MMSI. `VESSELFINDER_EMBED_ENABLED=True` may be set in application settings only after confirming the intended use is permitted. No shipped settings enable it. See the [usage and verification limits](docs/evidence/consolidation-2026-11-17.md). It is isolated third-party content, not our global search/detail API; no positions are scraped, and its actual browser behavior remains unverified.

Local personal-use evaluation only: `CARGO_OPEN_WATERS_PERSONAL_DEMO=true` with `dcd_project.settings_demo` opts into the no-key Open Waters name-prefix/MMSI adapter. It is OFF by default and is not activated by Render settings. The API's free tier is personal-use, not authorization for company operations. Coverage can be stale or absent; anonymous IMO and port search are unsupported. Returned source attribution and timestamps remain visible; registry enrichment is deliberately excluded. Read the [evaluation evidence and limitations](docs/evidence/consolidation-2026-11-17.md) before enabling any public deployment.

### Ship-name identity directory

The optional user-triggered name lookup reads Wikidata structured data (CC0), not AIS.
It returns a bounded set of records with checksum-valid IMO identifiers and requires
explicit identity selection. Names can be aliases, obsolete or ambiguous; verify the
IMO with the logistics provider. No match is not evidence that a vessel does not exist.
The next action is a separate, explicit external VesselFinder link. No positions,
photos or tracks are imported from that site. No container-to-ship assignment is inferred.
Only the submitted ship name is sent to Wikidata, not the cargo form. Transport bounds,
process-local cache and budgets protect the demo; they reset on process restart and
are not global quotas. Public operational use still needs an appropriate position provider.
Source and license: https://www.wikidata.org/wiki/Wikidata:Data_access

The submitted name lookup is an interactive, user-waiting request. Per MediaWiki's
[official maxlag guidance](https://www.mediawiki.org/wiki/Manual:Maxlag_parameter),
only that path omits the optional `maxlag` parameter. Background/noninteractive
calls retain `maxlag=5`. This does not disable request budgets, cooldowns, HTTP
429/503 handling, caching or the no-retry policy.

</details>

## Packing watcher details

**Optional packing watcher:** On the successive-container planner, select **Try packing more units**. The original largest-volume-first plan remains the fallback. If retryable units remain, the watcher compares one largest-footprint-first trial, with at most 20,000 extra candidate checks. It keeps a trial only if it completes within that work budget, respects the same input equipment/container cap, accounts for every unit once, passes the app's independent layout validator and places strictly more units. Check the shown container counts and price estimate: more placed units can require more containers. Review-held cargo stays held. Positive clearance allowances use the original plan until a separate allowance-aware validator is available. This is not runtime SLA, transport approval or proof of optimality. CSV and JSON exports use the same submitted watcher selection and deterministic solver.

**Suggested loading order:** In [the successive-container planner](https://cargo-fit-planner.onrender.com/multi/?demo=loading), load the synthetic demo, submit it, and play each container's top-down sequence, or advance one crate at a time. For unchanged upright floor layouts, the preview checks each rectangular swept path against cargo already in place. The simplified model assumes a centered door, level exterior staging, face contact, and at most one sideways shift at final depth. It does not check forklift access, real maneuvering clearances, door hardware, securing, lifting, or transport safety. Stacked loads, positive measured allowances (the movement model does not include envelope margins) and cases without a complete checked path get no fabricated sequence. CSV exports include per-unit step numbers/status; the JSON export also includes modeled waypoints.
