# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.1] - 2027-01-02

### Fixed
- 2027-01-02: `get_admin_boundary` and the other tools that look up an outline ask Overpass again when it is busy
  or drops the connection. They failed at the first try.
- 2026-12-31: PDF and PNG export work when the container does not run as root. Chromium was installed in root's home.

## [0.5.0] - 2026-12-30

### Added
- 2026-12-30: `geopandas_api` with `color_neighbours` numbers the polygons of a layer so that polygons that touch get
  different colours.
- 2026-12-28: the chat finds the buildings in an uploaded aerial photo with `raster_op` and TileTopia's op
  `find_buildings`.
- 2026-12-28: what is visible from a point on an uploaded DEM goes to the viewer action
  `analysis.viewshed` with the DEM's id. The chat used the platform's terrain and said that it was the DEM.
- 2026-12-28: the chat repairs lines and areas, cuts areas with lines and draws the skeleton of areas
  with the viewer action `toolbox.run`.
- 2026-12-28: `satellite_images` maps vegetation, water, burned land, moisture, built-up land, ground
  temperature or radar from the clear satellite images of a period, the difference of two periods, a trend
  over years, an unusual year, one day without clouds, or the growing season.
- 2026-12-28: `raster_op` takes a second raster, an outline from a layer, a column of a layer, and example
  places with a class, for the ops that need them.
- 2026-12-28: `query_network` answers traces, shortest paths, reach, separate parts and km positions on
  the networks and roads saved from the viewer. `find_nearest` with `travel_mode` finds the nearest by road.
- 2026-12-28: the chat sends requests for surfaces from points to the viewer action `analysis.surface`.
- 2026-12-28: `raster_values` answers the values of a user's rasters or of the platform's terrain
  at a place, and adds them as columns to a layer of points, or as statistics per polygon.
- 2026-12-27: `raster_op` lists TileTopia's raster ops in the chat, describes one, and runs one on
  a user's raster or the platform's terrain. The result is a private asset and appears on the map.
  It needs the editor or admin role.

### Fixed
- 2026-12-30: a request that is cancelled at shutdown ends its tool worker. With anyio 4.17.0 the worker kept running.

### Removed
- 2026-12-30: QGIS, because it is GPL. The tools `run_qgis_algorithm`, `list_qgis_algorithms`, `check_qgis_status` and
  `pyqgis_api` are gone. The image has no QGIS or `gdal-bin` packages and can be built for arm64.
- 2026-12-30: `--skip-crashing` of the tool sweep, no tool was marked for it.

## [0.4.0] - 2026-12-24

### Added
- 2026-12-23: `plan_transit_trip` has a `wheelchair` argument for step-free trips, and reports what
  was left out because its accessibility is unknown.
- 2026-12-23: `plan_transit_trip` marks rides with live times and quotes the agency's service
  alerts, also when no trip is found.
- 2026-12-23: files `ptolemy_query` writes have the dataset's id in a `ptolemy_dataset_id`
  column, and tools that make a layer from others write the ids of every input layer to it,
  one per line.

### Fixed
- 2026-12-23: tools and workflows that write onto an existing GeoPackage replace it. They added a
  second layer and the map showed the old one. A failed write or run keeps the old file.
- 2026-12-23: a failed upload keeps the dataset it was meant to replace, and an upload or a drawing
  replaces only the one made from the same filename or drawing name. Any other taken name is
  stored as `<name>_2`. `/upload` replies with `uploaded_filename` and `/draw` with `drawing_name`.
- 2026-12-23: `aggregate_by_region`, `spatial_join`, `find_nearest` and `voronoi` keep columns whose
  names clash, and report the names they wrote.
- 2026-12-23: `download_osm_data` keeps tags that differ only in case.
- 2026-12-23: a damaged Natural Earth download is no longer taken for the dataset.
- 2026-12-23: `/upload` answers 400 for a damaged or encrypted zip before anything is written
  or counted. It answered 500 and charged the daily budget.
- 2026-12-23: `run_qgis_algorithm` and `run_workflow` write the credits of their input layers
  to `ptolemy_attribution` in GeoPackage and GeoJSON outputs.
- 2026-12-23: `/upload`, `/draw` and `POST /tools/{name}` with `notify` return `notify_error`
  when the note did not reach the chat session, for example because the session expired.
- 2026-12-23: layers published to a live map have the credits and dataset ids of their
  features, so the viewer shows the credit and warns about private datasets.

### Changed
- 2026-12-22: `run_workflow` reads a shared natural earth file in place, with one approval. It
  needs geodukt started with `--shared-source-root natural_earth`. The advice to copy the file
  and plan again is gone.

## [0.3.0] - 2026-12-22

### Added
- 2026-12-22: `calculate_isochrones` has a `transit` mode with a `departure`. It draws how far
  bus, tram, subway, train and ferry get from a place by the GTFS feeds in itinera, one row
  per time.
- 2026-12-22: `ptolemy_query` has a `search_datasets` action. It finds published datasets by
  words and by a box, and replies with the licence, credit line, version, coverage and branch
  id of each. The viewer eval has a task for the `dataset.search` action.
- 2026-12-22: files `ptolemy_query` writes have the dataset's credit line in a
  `ptolemy_attribution` column, which the viewer shows on the map. A dataset with no
  credit line adds no column, and an export whose credit cannot be read fails.
- 2026-12-22: tools that combine layers or build new rows from them write the credits of
  every input layer to `ptolemy_attribution`, one per line. `trade_area`, `score_sites`,
  `aggregate_by_region` and `compare_layers` lost them, `spatial_join` and `find_nearest`
  renamed the column. QGIS and geodukt workflows do not write it.

### Fixed
- 2026-12-22: `trade_area` and `score_sites` named the sites of an uploaded table
  "site 1", "site 2" when its column was `Site` or `Address`, and dropped a row with no
  coordinates without a word. Names are matched without case, and the reply lists the
  rows left out and the sites listed twice at one place.
- 2026-12-22: `score_sites` sent one Overpass query per site and left out competition,
  transport and amenities for every site when one failed. It sends one query for all of
  them, and a query refused at capacity is sent again.

### Changed
- 2026-12-22: a driving area from itinera is no longer widened by 100 m, except around a
  single road. Ten Toronto areas of 10 minutes were 1.7 times Valhalla's and are 1.4 times.
  Walking and cycling areas are still widened.
- 2026-12-22: `score_sites` writes `population_source` when it measured population, and
  `competition_type` or `competitors_path` when it counted competitors. `trade_area` writes
  the competitor columns too.
- 2026-12-22: `trade_area` and `score_sites` write `osm_date`, the date of the local OSM
  extract, when they counted in it. `osmium` reads the date from the header of the extract.
- 2026-12-22: the `score_sites` and `trade_area` descriptions say that an order of importance
  needs weights, and that population needs no census layer.
- 2026-12-22: `trade_area` and `score_sites` write the names of the sites they left out to a
  `sites_left_out` column, a JSON list, so the viewer's report can name them.
- 2026-12-22: `score_sites` takes `minutes` and `travel_mode`, and then measures population,
  competitors, transit, amenities and green space inside that travel time. It counted
  people within 2 km for a request about a 10 minute drive. The reply has the figures and
  the weights beside the scores.
- 2026-12-22: population comes from census areas where the population directory has a
  `census.gpkg`, and from the GHS-POP raster outside them.
- 2026-12-22: the site and risk tools read OSM features from a local extract when one is
  installed. Ten Toronto trade areas took 147 s through Overpass and take 4 s.
- 2026-12-22: each test in `tests/test_nl_evals.py` runs as a new user in a new session.
  They shared one conversation, its saved memories and the uploaded layers. With
  `NL_EVAL_TOKEN` or auth off only the session is new.

## [0.2.0] - 2026-12-22

### Security
- 2026-12-17: a viewer command, map, plan or run report is taken only from the
  result of the tool that writes it. A site or layer name with a `__VIEWER_CMD__`
  line in it ran that command in the user's viewer, `sql_query` included, when any
  tool printed the name.
- 2026-12-17: `run_qgis_algorithm` takes an extent only as `xmin,xmax,ymin,ymax`, a
  point only as `x,y` and a CRS only as an authority code. QGIS opens any other
  value as a layer, so one that named another caller's file or a URL was opened. A
  PROJ pipeline is refused too, because it can name grid files.

### Fixed
- 2026-12-22: several people can chat at once. A tool call that found both worker slots
  taken failed after one second. It now waits up to 120 seconds, and callers take
  turns. `viewer_control`, `sql_query` and `list_outputs` take no slot any more.
- 2026-12-22: the first tool calls after a start could arrive together and leave
  shapely half imported, and every tool that imports it answered 404 until a restart.
  Tools are now loaded once at startup, one thread at a time, and again only when a
  tool file changes. They were loaded twice on every call, about 0.1 seconds each.
- 2026-12-22: `run_workflow` said the session has no credentials when geodukt refused
  a shared natural earth file. It now gives geodukt's reason and says to copy the
  file with `export_to_gpkg` and plan again.
- 2026-12-17: uploads. Metres with no CRS were stored as EPSG:4326 and are refused
  now. A GeoJSON in a projected CRS answered 500. The second of two zips with the
  same shapefile name inside was listed but never read, and a zip of several layers
  was read as its first one. Each zip is now one layer, stored as `<zip name>.gpkg`.
  A CSV of addresses is kept for `batch_geocode` instead of refused.
- 2026-12-17: `export_to_gpkg` onto an existing name left the old features in front
  of the new ones, so the map and every tool still read the old ones.
- 2026-12-17: while one user's layer was read or uploaded, every chat stream and
  `/health` waited. `/geojson` answers 413 for a file over 100 megabytes.
- 2026-12-17: a population count failed where the area is outside the GHS-POP
  raster, and was too low where it is partly outside. WorldPop answers there now. A
  deployment can put one raster in `population/` for every caller.
- 2026-12-17: `asset_readings` answered that agora is unreachable on AWS, where the
  executor cannot open a connection to it. It runs in the API process.
- 2026-12-17: a run that made a table or an image and then a map sent only the first
  of them, so a heatmap or table took the map's place. Every image and table is sent
  now, and the layers of all the run's maps are sent as one map. `emit_ui_spec`
  answers an error for an image file that does not exist and for a table with no rows.
- 2026-12-17: `find_nearest` failed on every call, because the pinned geopandas
  has no `k` for a nearest join. It works with `k` over 1 too, and leaves out an
  origin with no target within `max_distance_km`, as its description says.
- 2026-12-17: an Overpass query that ran out of time or memory is an error. Overpass
  answers 200 with no elements, so the tools said the place has no such features.
  `trade_area` now says when its OSM counts are empty because Overpass failed, and
  counts 0 where there are none.
- 2026-12-17: a tool that fails is marked as failed. 26 tools returned the exception
  as ordinary text, so the nightly sweep passed them and an MCP client got
  `isError: false`. They raise now, the traceback goes to the log only, and a reply
  that starts with ❌ or ERROR counts as a failure in both places.
- 2026-12-17: wrong answers that came back with no error.
  - `query_zonal_population` added nested isochrones together, so the people near
    the centre were counted once per ring, and answered 0 people for a raster that
    is not in degrees. A named raster that does not exist is now refused.
  - `score_sites` scored population 50 for every site, and a site whose Overpass
    request failed got 100 for competition. A criterion with no data at some site
    is now left out of every total and named in the reply. An unknown criterion is
    refused. `green_space_raw` is the percentage of the kilometre around the site.
  - `assess_environmental_risk` gave distances 1.6 times too long at London and
    green shares over 100%. A part Overpass did not answer for is now empty instead
    of LOW.
  - `get_admin_boundary` and `GET /stats` gave 2.6 times the area at London.
  - `download_osm_data` kept only the most common geometry type, and counted and
    measured two-way streets twice.
  - `service_gap` classed ground more than 15 km from the centre as a gap without
    looking for facilities there, and gave every cell the population of the whole
    raster cell under it. `population_weight` without a raster is now refused.
  - `voronoi` gave a point outside the boundary the whole boundary as its cell.
  - `ptolemy_query` exported 1,000 features and called it the branch. It now
    fetches all of them, up to 100,000 for `export` and under 10,000 for
    `query_bbox`, and refuses more than that.
  - `aggregate_by_region` gave every region the total of all regions with the same
    name, and changed an unknown `agg_func` to a sum.
  - `calculate_isochrones` drew a walking area for `drive`, and `compute_route` gave
    a driving route for `walk`. A mode other than `driving`, `walking` or `cycling`
    is now refused.
  - `calculate_isochrones` listed every time asked for when itinera had answered
    only some of them. A time with no area is now an error. The area around the
    streets itinera reached is widened by 80 to 100 m, so a short walk is no longer
    0 km2 in `trade_area`.
  - `trade_area` put a census column named `population` over the raster population.
    Census figures are now in `census_<column>_<sum or mean>`. A census area with no
    value pulled the mean towards 0. It is now left out, and the reply says so.
  - `download_population_grid` counted a rectangle and called it a radius.
  - `spatial_join` counted rows, so `how='left'` said every feature was inside and
    a point in three nested isochrones counted as three features.
  - `terrain_profile` drew missing elevation as 0 m, and its gain and loss were only
    the difference between the two ends.
  - `compare_layers` answered no overlap for lots under about 5,000 m2.
  - `generate_heatmap` used the given bandwidth in one direction only, and ignored a
    `value_column` the layer does not have.
  - `score_sites` counted a stop or a cafe with two matching tags twice.
- 2026-12-17: `download_natural_earth_dataset` answered 404 for rivers, lakes,
  coastlines and oceans.
- 2026-12-17: `geopandas_api` no longer has `sjoin`, which failed on every call, and
  `proximity_analysis`, which measured in a US west coast projection everywhere.
  `spatial_join`, `find_nearest` and `buffer_clip_dissolve` do that work.
- 2026-11-05: `viewer_control` accepts a `/tiles/` path on the viewer's origin,
  in `url` or `args.url`, so a line from `list_tilesets` runs. A path with a
  backslash, a percent escape, a query, an empty segment or a `.` or `..` segment
  is refused, and so is every other relative path. `list_tilesets` names an
  action only on a ready row, and its imagery line carries the required
  `layer_name`. The viewer eval suite gains a task with a `/tiles/` url.
- 2026-11-05: `list_tilesets` names the viewer action and arguments per asset
  type: the XYZ tile template and `data.add_service` for imagery, the asset id
  and `terrain.set_asset` for DEM terrain, and `tileset.json` only for point
  clouds, models and vectors. The system prompt sends imagery questions to
  `list_tilesets` too, and tells the model to run the viewer action named on the
  chosen asset's line. The viewer eval catalogue gains `terrain.set_asset`, with
  a task for each new path.
- 2026-11-04: the `filter_query` descriptions on `geopandas_api` and
  `download_natural_earth` say column comparisons instead of a pandas query,
  matching `attribute_filter_mask`. This text is sent to the model through
  `GET /tools` and MCP. `docs/DESIGN.md` now gives
  what a token holder can reach per deployment.
- 2026-11-03: a tool run in the executor stops when its caller disconnects,
  instead of holding its slot until the 840 s worker timeout. `/run/{name}`,
  `/tools/{name}`, `/workflow/approve` and the MCP endpoint watch for
  `http.disconnect`, the API closes its request to the executor, and the
  executor kills the worker's process group. `/chat/agui` closes its stream
  from sibyl when the viewer disconnects, so sibyl aborts the run. A
  `/tools/{name}` call with `notify` still runs to its end.
- 2026-10-19: the map tool's column check reads a layer's field names with
  `pyogrio.read_info` instead of reading every row, which `rows=0` still did.

### Added
- 2026-12-22: `regression` fits a number column on other columns of a layer, once for the
  whole layer (OLS) or around every feature (GWR), and maps where each effect is
  significant. geodukt's `POST /statistics` computes it. To stay under the manifest byte
  cap, six tool descriptions are shorter.
- 2026-12-22: `plan_transit_trip` plans a trip by bus, tram, train or ferry from the
  timetables loaded in itinera, leaving now or at a given time, or arriving by one.
- 2026-12-22: `spatial_autocorrelation` finds hot spots, clusters and outliers of a
  number column, or tests it with Moran's I. geodukt's `POST /statistics` computes it.
- 2026-11-05: `query_elements`, a tool over tiletopia's element API for IFC
  models: property keys, list with a filter, search, aggregate with group-by, and
  one element's properties. Answers are bounded and report what they left out,
  and tiletopia's filter errors reach the model unchanged. `list_tilesets` names
  it and the `tileset.*` element actions on an IFC model's line. A viewer eval
  task can name another tool to score with a top-level `tool` field, and tasks
  86 to 90 cover the element tool and actions. To stay under the manifest byte
  cap, 22 `output_filename` descriptions lose "Auto-generated if omitted", and
  `sql_query` and `assess_environmental_risk` lose sentences the system prompt
  also carries.
- 2026-11-05: the viewer eval uploads `eval-duplex.ifc` to tiletopia before a
  live run of tasks 86 to 88, or reuses a finished upload, through
  `evals/viewer/upload-eval-duplex.sh`. The file and its generator are under
  `evals/viewer/`. The minted eval token carries the editor role, which tiletopia
  needs for the upload and geolang needs to delegate tiletopia reads. The eval
  catalogue is recopied from viewtopia: the element actions take `ids` or
  `filter`, `layer` and `clear`, `tileset.section` takes `on`, `axis`,
  `position` and `flip`, and `bim.enter`, `bim.leave` and `bim.show_storey` are
  new, with tasks 92 to 94 and their result texts.
- 2026-11-05: viewer eval tasks score `ids` as a set, so order no longer counts
  and a repeated id fails. A live run resolves an element action's `filter`
  into ids through tiletopia's element list route and records them, so replay
  stays offline. A failed resolution request fails the task.
- 2026-10-19: `score_sites` and `trade_area` rows carry `feature_id` when their
  sites come from a ptolemy layer. `ptolemy_query` export keeps each feature's
  id as `ptolemy_id`, the way `query_bbox` already did, and `resolve_sites`
  passes it on.

### Changed
- 2026-12-22: viewer chats have `compare_layers` and `ptolemy_query` again. Their
  descriptions say to use `scenario.compare` for two branches, `dataset.list` to list
  datasets and `dataset.draw_branch` to draw one.
- 2026-09-26: `calculate_isochrones` and `trade_area` ask itinera at
  `ITINERA_URL` before any third party. A point inside the loaded extract
  gets one `/isochrone` request per contour. A coverage refusal, or itinera
  being unset or unreachable, still uses Valhalla for driving and a
  downloaded road network for walking and cycling.
- 2026-09-24: no tool calls Nominatim any more, directly or through osmnx.
  Place names go to geokode at `GEOKODE_URL`, and the outline of a named
  place or feature comes from Overpass by the OSM type and id geokode
  returns. A geokode miss is a miss. `batch_geocode` sends 100 addresses per
  request instead of one per second. `download_osm_data` checks the 50 km2
  cap against the place's bounding box before any download. With
  `GEOKODE_URL` unset, `geocode_place` answers from Natural Earth and the
  other tools refuse a place name. The map search box on the API's own page
  takes only `lat, lon`.
- 2026-09-24: `download_natural_earth_dataset` uses a shapefile already in a
  Natural Earth directory instead of downloading it again. When the shared
  `natural_earth/<scale>` directory cannot be written, it downloads into the
  caller's own `outputs/<caller>/natural_earth/<scale>`, which counts against
  `GEOLANG_OUTPUT_MEGABYTES_PER_CALLER_PER_DAY` and the outputs retention.
  Every Natural Earth lookup reads that copy after the shared sets.
- 2026-09-23: Nominatim and Overpass requests wait their turn across every
  tool run on the host, one request per host every 1.1 seconds, through a
  locked file per host. osmnx's requests are paced the same way. Before, only
  `batch_geocode` paced itself, and only within one call.
- 2026-09-23: each share is a file of its own under `outputs/.shares/`, so
  creating or reading one no longer rewrites or reads every share. At startup
  the API moves the shares in the old `outputs/.shares.json` there and deletes
  that file. `POST /share` answers `413` to a body over 1 MB.
- 2026-09-23: `run_qgis_algorithm` and `pyqgis_api` run only the QGIS
  algorithms on an allowlist of vector and raster processing, and
  `list_qgis_algorithms` shows only those, `qgis:topologicalcoloring`
  included. Anything that downloads, runs a script or a command, reaches a
  database or takes a QGIS expression is off it,
  `native:filedownloader` and `native:fieldcalculator` included, since an
  expression's `load_layer()` can fetch a URL. A refusal names the id.
- 2026-09-23: `/chat/agui` no longer counts chat runs.
  `GEOLANG_CHAT_RUNS_PER_DAY` and `GEOLANG_CHAT_RUNS_PER_CALLER_PER_DAY` are
  gone, sibyl caps runs and tokens per user in its database.
- 2026-09-23: `GET /models` and `PUT /model` forward the caller's bearer to
  sibyl, which keeps the active model per user. `PUT /model/default` sets the
  model a user starts on, admin only, checked by sibyl.
- 2026-09-23: an MCP token from `POST /mcp/token` only opens `/mcp`. Every
  other gated route, `POST /mcp/token` included, answers it with `401`.
- 2026-09-20: the viewer eval catalogue and suite carry `live.start`, which starts
  a live map from the chat, as task 77. The catalogue shows the reworded
  `history.show_live`, so "set map to live" no longer reads as that action.
- 2026-09-20: the viewer eval catalogue and suite carry the two panel actions
  viewtopia added, `panel.open` and `panel.close`, as tasks 74 to 76. Task 76
  asks for the Layers panel, a toolbar button rather than a menu entry.
- 2026-09-19: one tool run can no longer take the executor down for everyone on
  it. Every call the executor serves runs in a worker process of its own,
  pre-warmed, used once and then replaced, and the executor watches that
  worker's resident memory and the clock while it runs. A run over
  `GEOLANG_TOOL_MEMORY_LIMIT_MB` (3072) or `GEOLANG_TOOL_TIMEOUT_SECONDS` (840)
  has its worker killed and the caller is told which tool hit which limit.
  `GEOLANG_TOOL_MAX_CONCURRENT` (2) bounds the runs in flight, and a call past
  that is told the executor is busy. The plan and approval records stay in the
  executor process and a worker asks it over the pipe, so `plan_workflow`, the
  approve click and `run_workflow` read one set of records from three workers.
  It keys them to the outputs directory the call arrived with, so a worker
  cannot reach another caller's.
  A `download_osm_data` for every building in the City of Toronto had been
  growing until the container was OOM-killed, which left every user's chat dead
  for the two minutes ECS took to replace the task.
- 2026-09-16: documentation corrections. `requirements_client.txt` names
  geopandas, so the README and `api_reference.md` no longer say it names none of
  the geospatial libraries. `api_reference.md` listed three of the four tools
  that carry a downstream scope, leaving out `asset_readings` and its
  `agora:read`. `DESIGN.md` put the PERSONA constant at ~18 KB, it is ~15 KB.
  The README's `../sibyl` and `../geodukt` links and the `blob/main` viewtopia
  links in `architecture.md` and `viewer_integration.md` both answer 404 on
  GitHub, and now point at the repository and at `blob/master`.
- 2026-09-16: two viewer eval fixtures that asked for something other than what
  they scored. `scenario-compare-within-25-metres` said "pairing features
  within 25 metres", which reads as a nearest-neighbour job and drew
  `find_nearest` and `plan_workflow`, so it now asks for each feature's
  coverage reaching 25 metres, which is what `scenario.compare`'s `distance`
  does. The `find_feature` result text in `evals/viewer/reads_results.json`
  answered every query with two Kingsway matches, so `find-before-flying` was
  told about a substation when it asked for the old brewery, and it now carries
  an Old Brewery match as well. Unscored until a model server is back.
- 2026-09-02: the `/tools` manifest for `viewer_control` lists `action`, `name`
  and `args` and nothing else. It used to carry lon, lat, height, heading,
  pitch, duration, label, color, url, attribute and iso as fields of their own,
  left over from the fixed action list, and local models filled those instead
  of the catalogue action's parameters: a `layers.remove` run arrived with lat,
  lon and height and no `layer`. A twelve-task check on Qwen3.5 scored 0.64
  against 0.17 for the same tasks before the trim.

### Fixed
- 2026-10-04: every vector layer the API and the tools read is opened with
  the one GDAL driver its suffix names: GeoJSON for `.geojson` and `.json`,
  GPKG for `.gpkg`, and a `.shp` must start with the shapefile file code. Any
  other suffix is refused. Before, GDAL chose the driver from file content,
  and a GDALG document uploaded as `.geojson` read a local file outside the
  caller's folder into a layer, the same way the VRT document did. `GDAL_SKIP`
  now includes `GDALG`, which also covers the rasters and the QGIS algorithms.
  `ruff` refuses `geopandas.read_file` outside `src/core/layer_files.py`.
- 2026-10-04: a raster is opened with the GTiff driver only and must be named
  `.tif` or `.tiff`. A file named as a `run_qgis_algorithm` or `pyqgis_api`
  input is opened with its suffix's driver before QGIS sees it, and refused
  when that fails or when the suffix is none of `.geojson`, `.json`, `.gpkg`,
  `.shp`, `.tif` and `.tiff`, a `.csv` included. `ruff` refuses
  `rasterio.open` outside `src/core/layer_files.py`.
- 2026-10-04: `plan_workflow`, `approve_workflow` and `run_workflow` refuse a
  manifest whose source or sink path is written as a quoted key or inside an
  inline table. The path rewrite skipped those forms, so the path reached
  geodukt as the caller wrote it.
- 2026-10-01: `/upload` accepts only `.geojson`, `.json`, `.gpkg`, `.zip` and
  `.csv`, in any letter case, and answers `415` to any other suffix before
  anything is written or charged. Before, any other suffix went to GDAL, and a
  `.shz` skipped the zip caps. The API, the executor and its tool workers set
  `GDAL_SKIP` to include `VRT` and `OGR_VRT`, in the image and at import of
  `src`, so an uploaded VRT document no longer reads a local file outside the
  caller's folder into a layer.
- 2026-10-01: an uploaded `.zip` is capped at 100 entries and 200 unzipped
  megabytes when `GEOLANG_UPLOAD_MAX_ZIP_ENTRIES` and
  `GEOLANG_UPLOAD_MAX_UNZIPPED_MEGABYTES` are unset or empty. Before, a stack
  without them accepted any zip. Setting either to `0` still turns its cap off.
- 2026-09-24: `POST /draw` answers `413` to a body over 1 MB and charges the written GPKG to the daily upload budget.
- 2026-09-24: `filter_query` in `geopandas_api` and
  `download_natural_earth_dataset` no longer goes to pandas `query`. It is
  parsed and applied as column comparisons with ==, !=, <, <=, >, >=, in and
  not in, joined with and, or and not, and anything else is refused. A QGIS
  layer argument accepts only `|layername=<name>` after the file, and a file
  parameter of `run_qgis_algorithm` must be a string. An upload named with no
  stem, like `...zip`, is refused. `/export-png` and `/export-pdf` cap width
  and height at 3840, run one export per caller and 2 at once, and stop a
  render after 60 seconds.
- 2026-09-23: chat answers about a layer's attributes come from the data.
  `geopandas_api` `read_file` returned `str(gdf)`, which for the 169-column
  Natural Earth countries table shows neither `NAME` nor `POP_EST`, so
  gpt-oss-120b made up European populations and said they came from
  `POP_EST`. It now lists the columns and returns the rows of the ones named in
  a new `columns` argument, up to 300. Its call arguments are collected before
  its imports, so `os`, `traceback`, `gpd` and `Point` no longer reach
  `gpd.read_file`. `download_natural_earth_dataset` adds `.gpkg` to an
  `output_filename` given without it, which a QGIS call had failed to open.
- 2026-09-23: the map inferred from a run's text no longer loads layers nobody
  named. With a reply naming none of the written files every layer was kept,
  and after a `list_outputs` call 14 old outputs went onto the map. An empty
  match now sends no `ui_spec`, and `list_outputs` results are never read for
  one. The `Saved to outputs/` fallback is gone.
- 2026-09-23: `emit_ui_spec` refuses a `shade_by` column the layer file does
  not have, and names the columns it has. The viewer could not apply it while
  the model was told the map was drawn.
- 2026-09-23: prompt fixes from a hosted preview chat. The persona's worked
  `emit_ui_spec` example is prose, since the model copied its arguments into
  the reply as a JSON block instead of calling the tool, and the viewer
  instructions say every tool is called as a tool call. In chat mode the model
  is told no toolbar or menus are visible, so it runs the action rather than
  sending the person to a button: it had pointed at a "Legend button". The
  persona says to admit when no tool or action does what was asked, names
  unique values (QGIS categorized) and choropleth (QGIS graduated) colouring,
  and sends "neighbours in different colours" to `qgis:topologicalcoloring`
  followed by shading by `color_id`.
- 2026-09-01: the import filter probes the QGIS system paths too. `qgis` is
  importable only after `qgis_session` appends `/usr/lib/python3/dist-packages`
  to `sys.path`, so `find_spec` missed it in the platform image and the
  manifest dropped `pyqgis_api` there, failing the nightly tool sweep two
  nights running.

### Added
- 2026-09-23: `GEOLANG_USER_DATA_RETENTION_DAYS`, off by default, deletes
  uploads in `user_data/` last written longer ago than that, in the daily
  outputs sweep. Both sweeps now reach files at any depth, so an unzipped
  upload's folder goes too. An upload whose file is gone drops out of the
  caller's catalogue.
- 2026-09-23: tool run limits, each off when unset. `GEOLANG_TOOL_RUNS_PER_DAY`
  and `GEOLANG_TOOL_RUNS_PER_CALLER_PER_DAY` cap tool runs per UTC day,
  `GEOLANG_TOOL_RUNS_AT_ONCE_PER_CALLER` caps one user's runs in flight, and
  `GEOLANG_OUTPUT_MEGABYTES_PER_CALLER_PER_DAY` caps how much a user's runs
  add to their outputs directory per day. They are counted where every tool
  call goes through, so `POST /tools/{name}`, `POST /workflow/approve`, MCP
  and sibyl's chat tool calls all count, and a refused call gets 429.
- 2026-09-23: viewer eval tasks 79 to 83, 82 in all. Three colour a European
  countries layer with `layers.shade_by`, by `NAME` for "each country a
  different colour" and "unique values", by `POP_EST` for "a choropleth of
  population". Two open the legend panel. The catalogue is recopied from
  viewtopia 62b40a66. `tests/test_nl_evals.py` gains a European populations
  run that checks Switzerland's 8574832 reaches the answer, and a topological
  colouring run, both asked with the chat-mode viewer prompt.
- 2026-09-23: `score_sites` writes a `<criterion>_weight` column beside
  each `<criterion>_score`, so the viewer's site weights panel starts from the
  weights the ranking used.
- 2026-09-20: `trade_area`, one call that answers how many people and
  competitors sit within N minutes of each candidate site. It builds one
  travel-time band per site and writes a polygon per site carrying
  `population`, `competitors`, an `anchor_<category>` count per traffic
  generator, and any column of a census layer summarised area-weighted
  (`demographics_columns` reads `population:sum,median_income:mean`). Overpass
  is asked once for every band at once rather than once per site. The sites and
  the competitors can both be the user's own layer: `sites_path` takes an
  uploaded or exported layer of points or polygons, `competitors` takes either
  a layer filename or an OSM category. `score_sites` takes `sites_path` and
  `name_column` too, and `competitors_path` counts the user's own competitor
  layer within 1 km of each site instead of the OSM tags.
  Four modules the loader skips now hold what the tools share:
  `_sites.py` resolves names, `lat, lon` pairs or a layer into sites,
  `_isochrones.py` holds both isochrone paths, `_population.py` the GHS-POP
  zonal sum and the WorldPop fallback, and `_osm_tags.py` the category to tag
  map. `calculate_isochrones`, `download_population_grid`, `download_osm_data`
  and `score_sites` call them instead of carrying their own copies.
- 2026-09-01: a tool module can declare `TOOL_SUPERSEDED_BY`, the viewer
  actions that do its job on the map. `/chat/agui` sends sibyl the names of
  the offered tools whose action the run's catalogue lists as `without_tools`,
  and the viewer eval sends the same. `terrain_profile` names
  `analysis.terrain_profile` and `analysis.cross_section`,
  `calculate_isochrones` names `analysis.travel_time`: Qwen3.5 took the tool in
  six of six runs with both on offer, after two rounds of prose saying not to.
- 2026-09-01: a viewer eval task can carry a `[snapshot]` table whose fields
  replace the shared snapshot's for that task. `change-to-3d` and
  `renderer-back-to-the-globe` are asked from the map tab, as their notes
  always said; the shared snapshot sits on the globe tab, where `renderer.set
  cesium` was a defensible answer the scorer marked zero.
- 2026-09-01: `evals.viewer_runner --transcripts PATH` appends every event of
  every run as JSON lines, labelled by task and run. The report keeps only the
  best call per run, so a task that scored zero could only be guessed at.
- 2026-09-01: the viewer eval answers the model's calls the way the viewer
  does. A call the viewer would refuse comes back as `<name> failed: <message>`
  and a `[reads]` action's result as `Result of <name>: <text>`, each as its own
  message into the same session, at most twice per task. The result texts are a
  new fixture, `evals/viewer/reads_results.json`, one per catalogue entry marked
  `reads`. Tasks that read before they act were scored on a first turn the
  viewer never leaves the model in.
- 2026-08-31: the viewer eval covers `live.watch_region`, 72 tasks. The
  catalogue fixture is recopied from viewtopia.

### Changed
- 2026-09-01: the viewer instructions end with one precedence rule: a listed
  action that does what the person asked is called before any other tool,
  whatever a persona rule says about that kind of request, and `find_feature`
  comes before `geocode_place` for "where is X" and for anything named that is
  not a town, a city or a street address. Qwen3.5 transcripts against the
  trimmed manifest sent an elevation question and a cross section to the
  `terrain_profile` tool, travel-time bands to `calculate_isochrones`, a STAC
  search to `sql_query`, a branch comparison to `list_outputs` and
  `ptolemy_query`, and "where is the Kingsway substation?" to `geocode_place`.
- 2026-09-01: the eval harness waits 180 s per chunk instead of 90. sibyl sends
  nothing until a model turn ends, and a cold llama-server slot on hercules
  spends about 100 s reading the 18k-token viewer prompt, so a run whose slot
  was evicted was cut short before its first event and scored zero.
- 2026-09-01: `geocode_place` is described as a lookup of world place names and
  addresses, and points a feature on the user's map at `find_feature`.
  `sql_query` says that attaching a remote CSV or Parquet URL as a table is the
  viewer action `sql.attach_url`. The viewer instructions put `find_feature`
  ahead of any geocoding tool for what the person named on the map. In
  transcripts "where is the Kingsway substation?" went to `geocode_place` and
  `download_osm_data`, and an attach went out as a DuckDB `ATTACH` statement.
- 2026-08-30: `GET /tools` offers a tool only where its imports resolve. The
  tools import their dependencies inside their function bodies, so a client-only
  install advertised 16 tools that raised ModuleNotFoundError when called, and
  `pyqgis_api` wherever the QGIS bindings are absent. Each tool left
  out is named in the startup log with the packages it needs.
  `src/agents/tool_imports.py` reads the requirement from the source: an import
  a try catches ImportError around is optional, and so is one under a try
  catching Exception unless that try is the tool's body-wide error wrapper.
  `requests` and `scipy` are now pinned in `requirements.txt` rather than
  arriving through osmnx and scikit-learn.
- 2026-08-28: `PUT /model/providers` and `DELETE /model/providers/{id}` are
  proxied to sibyl so the viewer can keep several cloud APIs and local
  servers. `PUT /model/cloud` still rewrites the default `cloud` provider.
  Keys are write-only.
- 2026-08-28: a workflow may run `spatial_join`. geodukt takes `join` as the
  other step, so eval task 10 is a real join rather than a negative
  "unavailable" case, and the agent no longer tells the model to leave it out
  of a manifest.

### Added
- 2026-08-27: the viewer eval covers every action the viewer offers. 16 tasks
  under `evals/viewer/tasks/` for the terrain, scene, data, STAC and SQL actions
  that shipped on 2026-08-26, and `snapshot.json` and `catalogue.json` refreshed
  from viewtopia's own fixtures, so the state the eval sends is what
  `buildViewerSnapshot` builds. The old state carried a dataset list and a feed
  list the viewer has never sent, and named the live document `liveDocument`
  where the viewer says `live`. The scorer now reads `documentId` as an id, so a
  model answering with the live document's id still scores.
- 2026-08-26: `download_osm_data` fetches one named feature whole. `feature_name`
  takes the feature's own geometry from Nominatim rather than searching an area,
  so a river, motorway or canal arrives entire instead of cut off at whichever
  place was searched. `data_type` picks between same-named hits, so "River
  Thames" as `waterway=river` cannot land on a pub. `radius_m` sets the search
  radius around a `lat,lon` place or a geocoded address, replacing the hardcoded
  1000 m and 2000 m.

### Fixed
- 2026-08-26: `download_osm_data` refuses a named-feature lookup rather than
  drawing the wrong thing. It used to take Nominatim's first hit when none
  carried the requested tag, so `feature_name="river"` as `waterway=river`
  returned relation 2604751, a civil parish called River near Dover, for a
  question about Benghazi. A hit must now carry the tag, a kind of feature
  passed as a name ("river", "waterway") is refused with the `place_name` plus
  `data_type` form to use instead, and `data_type` resolves "rivers" and
  "river" to `waterway=river` and a bare key like "waterway" to `waterway=*`
  rather than to `amenity=rivers`, which could never match anything.
- 2026-08-26: `download_osm_data` no longer reports inflated feature counts for
  a large place. osmnx splits an oversized area into overlapping Overpass
  sub-queries and concatenates every response before indexing, so the same way
  arrived up to five times: "South East England" reported 1872 river features
  that were 468. Duplicate `(element, id)` entries are dropped, and the return
  says when a query was subdivided, which was the difference between a fast call
  and four silent minutes.
- 2026-08-25: the viewer tells the model what it is looking at and what it can
  be told to do. `/chat/agui` reads the AG-UI `state` field, whose `viewer` half
  is the viewer's own snapshot and whose `actions` half is the catalogue of
  named actions it can run, and `src/api/viewer_state.py` renders both into the
  run's system prompt. `viewer_control` gains `run`, which carries a catalogue
  name and its arguments back as
  `{"action": "run", "params": {"name": ..., "args": {...}}}`, and accepts
  `args` written as JSON text because small local models send it that way. A
  request with no catalogue sends the persona unchanged. `evals/viewer/` holds
  40 golden tasks over a fixture snapshot and catalogue, scored by
  `python -m evals.viewer_runner`.
- 2026-08-25: a chat question reaches the map it was asked from. `/chat/agui`
  binds the `X-Agora-Document` header for the length of the stream and the run
  request sends the bound document to sibyl, which puts it back on every tool
  call of that run. Without the header the body carries no `document` and the
  run reads no map.
- 2026-08-25: `asset_readings`, a tool that answers what the sensors on a live
  map are reporting. It reads agora's `GET /documents/{id}/assets` as the caller,
  or `/assets/at?t=` for a moment in the past, and filters by reading kind, one
  asset, a value above or below a threshold, or the assets that have gone
  offline. The answer carries each asset's latest value per kind, how many assets
  the map has, how many are offline, and a summary line, capped at 200 assets.
  Agora refusing the read comes back as the tool's error text rather than an
  exception. The tool exchanges for an `agora:read` token, which agora requires
  on every GET a tool token makes.
- 2026-08-25: `X-Agora-Document` also names the map a tool call reads. The
  document id travels in a context variable beside the caller's bearer, set by
  `POST /tools/{name}`, the MCP tool call and the isolated executor, so a tool
  can ask which map it was called from. Only a document id binds: agora answers
  its asset routes to members, and a share link guest is not one.
- 2026-08-25: the caller's bearer reaches sibyl on every session call. sibyl now
  decides session ownership from that token, so `sibyl_request` sends the
  `Authorization` header it is given and the five `/sessions` routes pass the
  caller's own along. `notify_agent` takes the token too and its three callers,
  the `notify` branch of `POST /tools/{name}`, `/upload` and `/draw`, hand theirs
  over, so a `thread_id` naming someone else's session appends nothing to it.
  Before this, any platform-authenticated caller could list, rename, delete or
  write text into another user's session, and appended text landed in that
  session's model context.
- 2026-08-24: output files are deleted by age. `src/api/outputs_retention.py`
  walks every caller directory under the outputs root once at API startup and
  once a day after that, deletes the regular files last written more than
  `GEOLANG_OUTPUTS_RETENTION_DAYS` ago, default 30, and removes a caller
  directory the pass emptied. A symlink is neither followed nor deleted, and a
  caller directory that is itself a symlink is skipped. `0` keeps everything.
  Each pass logs the files removed and the bytes freed, and a delete that fails
  is logged and skipped. The task starts in the API server's lifespan and
  nowhere else: the executor mounts the same volume, and one deleter is enough.
  `DELETE /outputs/{filename}` only ever reached the caller's own directory, and
  a file no tool announced was deleted by nothing.

### Fixed
- 2026-08-25: a token carrying agora's `agora_use` claim is refused wherever a
  platform token is required. `platform_token_error` rejected only `token_use`,
  so agora's long lived sensor feed token, signed with the same
  `PLATFORM_JWT_SECRET` and carrying no `role`, passed `require_platform_token`
  and opened every route behind `platform_auth` as the feed's uuid.
  `source_token_role` and `exchange_tool_token` reject it too, so a tool that
  needs no downstream scope cannot mint a tool token for a feed.
- 2026-08-25: `emit_ui_spec` called with no `layers` and nothing written in the
  last 15 minutes returns a map spec with an empty layer list, prefixed by a
  note saying the map has no data and what to do about it, instead of an error.
  grok omits the argument, and the error made it repeat the same call until
  sibyl aborted the run after three identical failures, so the user got
  RUN_ERROR and no map at all. A `layers` string that parses to no usable entry
  is still an error.
- 2026-08-24: a note about an upload, a drawn shape or a viewer-run tool goes
  only to the sibyl session the caller names (`thread_id` on `POST /upload`,
  `POST /draw` and `POST /tools/{name}`), and to nowhere without one. It used
  to go to sibyl's process-wide active session, so the tool sweep's fixture
  uploads under their own token put 351 "Filename for tools:
  sweep_polygons.geojson" notes into a person's chat session, whose model then
  named a file it could not reach five times in one run. The viewer sends its
  chat session's id on `run_workflow`. Sessions still carry no owner, recorded
  in viewtopia's DESIGN_TODO.
- 2026-08-24: `buffer_clip_dissolve` buffers in an azimuthal equidistant
  projection centred on the point instead of EPSG:3857, so `buffer_km` is the
  distance on the ground. At Athens a 3 km buffer came out 2.4 km wide.
- 2026-08-24: `geopandas_api` no longer advertises `buffer` and `to_file`.
  Both resolved through `getattr(geopandas, name)`, which has neither, so
  every call failed with "GeoPandas has no 'buffer'". The `distance` and
  `driver` arguments that only they read are gone with them, and a test keeps
  every advertised name backed by a branch or a real geopandas function.
- 2026-08-24: `geopandas_api` names the file it wrote the way every other tool
  does, `Saved to outputs/<name>` instead of an absolute path. The sweep's
  cleanup and any client reading announcements missed its files.

### Changed
- 2026-08-26: `calculate_isochrones` and `score_sites` each make one request
  where they made one per threshold or per site. The driving branch asks
  Valhalla for every contour in a single POST and labels each returned ring
  from its own `properties.contour`, so a contour the server drops no longer
  shifts the labels onto the wrong polygons. `score_sites` fetches every site's
  elevation from OpenTopoData in batches of 100 before it scores anything, and
  the `flood_risk` criterion reads that list instead of calling the network per
  site.
- 2026-08-26: `assess_environmental_risk` fetches its water, green space,
  industrial and major road layers in one Overpass query instead of four, split
  by tag afterwards, with the request capped at 90 s. Four queries over Paris
  at 5 km took 3.5 minutes and read as a hung chat, one takes about 30 s. A
  failed query names "OSM layers" once in the tool's warnings.
- 2026-08-26: sibyl's model config moves to two variable pairs.
  `SIBYL_CLOUD_API_KEY`, `SIBYL_CLOUD_API_BASE` and `SIBYL_CLOUD_MODELS` name
  the cloud models, `SIBYL_LOCAL_API_BASE` and `SIBYL_LOCAL_MODELS` add local
  ones, and `XAI_API_KEY` is gone from `.env`. `docker-compose.yml` passes all
  of them through to the sibyl service and reaches a host llama-server through
  `host.docker.internal`. The evals decide whether a run spends cloud credits
  from the active profile's `server` field rather than from a `cloud` id.
- 2026-08-24: `buffer_clip_dissolve` takes no `input_path` to mean "save the
  buffer polygon itself": one EPSG:4326 polygon with `center_lon`,
  `center_lat` and `buffer_km` as properties. Before this no tool could answer
  "show me Athens with a 3 km buffer": the model clipped its own geocoded
  point to the circle and presented that point as the buffer. The success text
  now says `Saved to outputs/<name>` rather than the absolute container path,
  which the model had failed to hand on to `emit_ui_spec`.

### Added
- 2026-08-24: `run_workflow` refuses a plan the user never approved. The viewer's
  approve button posts the plan's own manifest to `POST /workflow/approve`
  before it posts the run, that marks the plan record in
  `src/core/planned_manifests.py` approved, and a manifest without one is
  refused with an error telling the model to ask the user rather than retry.
  Approving text nobody planned records nothing, planning again drops the
  earlier approval, and an approval expires with its plan. The route dispatches
  `approve_workflow`, a tool module kept off `GET /tools`, off
  `POST /tools/{name}` and off `/mcp` by `TOOL_APPROVAL_ROUTE_ONLY`, so the
  record of a person pressing a button is not something a model can ask for; it
  is a tool module at all because the record has to land in the process that
  runs `plan_workflow` and `run_workflow`, which is the executor when one is
  configured. `run_workflow` declares `TOOL_NEEDS_USER_APPROVAL`, which drops it
  from `/mcp` the way `TOOL_RUNS_CALLER_CODE` drops `sql_query`: an agent
  reaching that endpoint has no viewer to approve in, so it could never get
  past the gate. The nightly sweep presses approve for its `run_workflow` entry
  through the same route the button posts to.

### Fixed
- 2026-08-24: the QGIS tools work more than once per process. Each of
  `check_qgis_status`, `list_qgis_algorithms`, `run_qgis_algorithm` and
  `pyqgis_api` built its own `QgsApplication` and, for two of them, called
  `exitQgis()` after; a second `QgsApplication` in the same process dies with
  SIGSEGV, so whichever QGIS tool ran second killed the executor and every tool
  called after that reported it unreachable. `src/core/qgis_session.py` now owns
  one session per process: it bridges the system QGIS python paths onto
  `sys.path`, builds the application on first use, adds `QgsNativeAlgorithms`,
  initialises the processing plugin, and never calls `exitQgis`. A failed start
  is remembered and re-raised rather than retried, because the retry is the
  crash. `pyqgis_api` also gained the paths, so it reaches QGIS in the platform
  image at all, and returns every failure behind the ❌ marker instead of a
  plain string the sweep read as a pass. The four tools lost their
  `crashes_executor` marks in `tool_sweep/arguments.py` and are now `offline`,
  so the per-push suite runs them wherever the QGIS bindings are importable and
  skips them where they are not.

### Added
- 2026-08-24: every advertised tool is run through the real HTTP path by a
  nightly sweep. `python -m tool_sweep.runner` reads `GET /tools`, uploads the
  two sample layers the path-taking tools name, then posts `POST /tools/{name}`
  once per manifest entry with the arguments in `tool_sweep/arguments.py`. Each
  tool's name, outcome, duration and truncated message is appended to a JSONL
  file as that tool finishes, so a killed run still says where it died, and the
  run exits nonzero if anything failed. A manifest tool with no entry in the
  table is one of those failures, so a new tool cannot ship unswept. Tools that
  can reach a third party are marked and listed apart from broken ones in the
  summary. `--only` pulls in whatever an entry names in `after`, which is how
  `run_workflow` gets its `plan_workflow`. `--skip-external` and
  `--skip-crashing` narrow a run to what is deterministic.
  `tests/test_tool_sweep.py` runs the 16 offline entries of the same table
  through the in-process app on every push, and checks the tool count and
  catalogue in `README.md` and `docs/api_reference.md` against the loaded
  manifest. viewtopia's `platform-sweep.yml` runs the full sweep nightly.
- 2026-08-24: `run_workflow` refuses a manifest `plan_workflow` never validated,
  where before the plan-then-run order was only asked for in the persona. A
  successful plan records the sha256 of the confined manifest text under the
  caller's own directory name, and a run whose text has no record answers with
  an instruction to call `plan_workflow` first instead of reaching geodukt. An
  edited manifest, another caller's plan, and a plan from before a restart are
  all refused. A record is kept for an hour, 32 per caller, so retrying the
  approved pipeline does not need a re-plan. `src/core/planned_manifests.py`
  holds the store, in core because the tool loader imports and reloads tool
  modules under a second package name.
