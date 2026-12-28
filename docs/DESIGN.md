# Design Notes & Planned Improvements

Living document. Architecture overview is in [architecture.md](architecture.md); HTTP surface is in [api_reference.md](api_reference.md). This file captures known weaknesses, refactor proposals, and ideas not yet ready for a ticket — so future contributors (and Claude sessions) can pick up the thread.

## Status legend

- 🔴 Security / correctness — should land soon
- 🟡 Code health — meaningful improvement, no user-visible change
- 🟢 Product / cross-repo — depends on other parts of the suite

---

## The sibyl split

The agent loop runs in **sibyl** (Rust, `../sibyl`, port 8090). GeoLang keeps the FastAPI app, the tools, the persona, the marker parsing, and the AG-UI rendering.

| Concern | Owner |
|---|---|
| LLM calls, tool-call loop, sessions, history | sibyl |
| Tool implementations, persona text, viewer protocol, file I/O | geolang |

The contract in both directions:

- `GET /tools` on geolang returns `{"tools": [{"name", "description", "parameters"}]}`, built from the modules under `src/agents/tools/` whose third-party imports this install can satisfy. `parameters` is `TOOL_SCHEMA.model_json_schema()`. [`src/agents/tool_imports.py`](../src/agents/tool_imports.py) reads the requirement off the module source, since the tools import their dependencies inside their function bodies, and counts `qgis` as present when it resolves on the QGIS system paths `qgis_session` bridges onto `sys.path`.
- `POST /tools/{name}` with `{"args": {...}}` runs the tool and returns `{"result": "<string>"}`. Validation errors and exceptions come back as `200` with a ❌ result so the agent can recover. The routes are sync `def`, so FastAPI runs them in its threadpool, tools block for minutes.
- `POST /runs` on sibyl takes `{"system_prompt", "message"}`, plus `user_token`, `thread_id`, `document` and `without_tools` where the request has them, and streams NDJSON events (`text`, `tool_call`, `tool_return`, `error`, `done`). `agent_event_stream` normalises those into the `(kind, payload)` tuples the AG-UI renderer consumes.

`PLATFORM_JWT_SECRET` is required to start. With it, every route that runs code, writes a file, or reads back a session or a user's data requires a live HS256 platform token and answers `401` otherwise. `/health`, the `GET /tools` manifest, the static viewer, reading a share by id and reading a live layer by its token stay open. `GEOLANG_ALLOW_UNAUTHENTICATED=1` opens all of it, and is the only way to get there.

## Where tool code runs

A tool hands caller-written arguments to geopandas and QGIS, so a process running one can be made to run other things. The API process holds `PLATFORM_JWT_SECRET`, which signs a token for any user on any service, so with tools in it no tenant can be promised isolation from another.

`GEOLANG_EXECUTOR_URL` moves tool code into [`src/api/executor.py`](../src/api/executor.py), a process given no signing secret, no service account and no model key. `POST /tools/{name}` and the MCP `call_tool` both go through `execute_tool` in [`src/core/tool_executor.py`](../src/core/tool_executor.py), which forwards or runs locally; the split is invisible to sibyl and to MCP clients. `asset_readings` always runs in the API: it calls agora and opens no file, and on AWS agora's security group admits the API and not the executor. `raster_op` and `satellite_images` run in the API too: each sends JSON to tiletopia, opens no file, and waits up to 180 seconds for a job, which would take one of the executor's two worker slots.

What stayed in the API: the platform gate, token exchange, minting MCP tokens, and the live-document write. What crosses to the executor: the tool name, its validated arguments, a role-free token with only that tool's downstream operation scopes, and the name of the outputs directory the call's files belong in. A separate `agora:write` token is minted after the tool returns and never crosses into the executor.

That last one crosses because the executor cannot work it out: turning a bearer into a subject needs the signing secret it is deliberately not given, so left to itself it would write every caller's files to one directory. The API sends the name it verified, `anonymous` included, and the executor re-checks that it is a single path component of the shape the naming produces. A name that fails is refused rather than replaced with a shared one.

Arguments are validated on both sides. The API's copy fails fast and keeps an unknown tool off the wire; the executor's is the one that matters, because the endpoint is on a network.

Inside the executor a call runs in a worker process of its own, apart from the three tools below that need none, started ahead of time with the `spawn` context, used for one run and then replaced, so nothing a run leaked is there for the next caller. [`src/api/tool_worker_pool.py`](../src/api/tool_worker_pool.py) watches that worker's `VmRSS` and the clock, and kills it at `GEOLANG_TOOL_MEMORY_LIMIT_MB` (3072) or `GEOLANG_TOOL_TIMEOUT_SECONDS` (840, under the 1100 seconds the API waits for an answer), replying with a sentence that names the tool and the limit so the model can pass it on. `GEOLANG_TOOL_MAX_CONCURRENT` (2) is how many runs may be in flight. One `download_osm_data` for every building in a city used to grow until the container was OOM-killed, which took the executor down for every user on it. It now costs its own caller an answer. The plan and approval records outlive the call that made them and a worker does not, so a worker asks the executor over the same pipe and the executor holds them, which is what keeps `plan_workflow`, the approve click and `run_workflow` reading one set of records across three workers. The executor keys a record to the outputs directory the call arrived with and ignores any caller the worker names, because naming one is something tool code could do.

A call that finds every worker slot taken waits in [`src/api/tool_run_queue.py`](../src/api/tool_run_queue.py). A caller is an outputs directory. The next free slot goes to the caller with the fewest runs going, callers with as many going take turns, and one caller's runs start in arrival order. Ungated calls all share the `anonymous` directory, so they are one caller here. A caller who disconnects leaves the queue within 50 milliseconds. A run that has waited 120 seconds is refused with a sentence that tells the model the service is busy and not to call a tool again in that reply. 120 seconds leaves at least 180 of the 300 for which the run's token is valid, and stays under sibyl's 600 for one tool call. `GEOLANG_TOOL_TIMEOUT_SECONDS` counts from the moment the worker is given the run, so the wait is not part of it, and the API waits 1100 seconds for an answer to cover the wait, the worker start and the run.

A tool module that sets `TOOL_NEEDS_NO_WORKER = True` runs in the executor's process and takes no slot. `viewer_control` and `sql_query` turn checked arguments into a viewer command, and `list_outputs` takes no argument and reads file names and sizes from the caller's own directory. A tool that opens a file, makes a request or parses more than its schema does must not set it: nothing limits its memory or time there, and a crash ends every run. The per-caller limits in [`tool_run_limits.py`](../src/api/tool_run_limits.py) are checked in the API before either path, so they count these three tools too, and a run waiting in the queue counts as one of the caller's runs in flight.

A run ends when its caller disconnects. The routes that run a tool read `http.disconnect` from uvicorn's `receive`, which arrives when the socket closes, and set a `threading.Event` that the pool's polling loop checks. Each hop passes the disconnect down: `/chat/agui` closes its stream from sibyl, sibyl aborts the run and drops its request to `/tools/{name}`, the API cancels its request to the executor, and the executor kills the worker's process group, which includes any process QGIS started, and frees the slot. A peer that vanishes without closing its socket sends no disconnect, so `GEOLANG_TOOL_TIMEOUT_SECONDS` still ends that run. A tool running in the API process has no worker to kill and runs to its end. A `/tools/{name}` call with `notify` also runs to its end, because it reports to the session and CloudFront drops a POST whose origin is silent for its response timeout.

`GEOLANG_EXECUTOR_SECRET` says the caller is the API. Whoever is inside the executor already knows it, which is the point: it claims nothing about that process, it keeps anything else on the network from running tools there. The executor refuses to start without it.

Unset, tools run in the API process, which is the standalone stack, the test suite, the eval harness and any single-tenant self-host. Nothing in the process can tell one deployment from the other, so this is not refused: the API logs a warning naming the cost when the gate is on and no executor is configured.

A tool holds a bearer while it runs, but that bearer expires within five minutes and only carries the exact downstream operation scopes mapped to the tool name. Unknown tools and tools with no downstream service need get an empty scope array.

`outputs/` is one directory per caller, named for the `sub` of the token that arrived and created on first use. The routes that serve a file by name resolve it inside that directory, so one user's filenames and files are not another's to list or fetch. A caller with no verified subject, which is every caller when the gate is off, writes to a fixed `anonymous` directory that no subject can name. Files written before either split stay in the parent, in both trees, and are no longer listed or served. That hides uploads that predate it, which was accepted rather than migrated.

An output file has a lifetime, since the caller's own `DELETE /outputs/{filename}` reaches only their directory and a file no tool announced is deleted by nothing. [`src/api/outputs_retention.py`](../src/api/outputs_retention.py) walks every caller directory at API startup and once a day after that, deletes the regular files at any depth last written more than `GEOLANG_OUTPUTS_RETENTION_DAYS` ago, and removes a directory it emptied. With `GEOLANG_USER_DATA_RETENTION_DAYS` set it does the same to the caller directories under `user_data/`. It leaves each caller's upload catalogue alone, and `load_catalogue` drops an entry whose file is gone, so a sweep never has to rewrite a catalogue an upload may be writing at the same time. It runs in the API server and not in the executor, which mounts the same volume, so one process is the only deleter. Files in the outputs parent itself, the ones that predate the per-caller split, are left where they are: nothing serves them either.

`user_data/` is split the same way and by the same name. The directory a caller uploads into is `user_data/<their-directory>/`, from the same subject and the same `caller_directory_name`, so one caller is one name in both trees and nothing has to map between them. `catalogue.json` moved inside it, so a caller's catalogue lists their uploads and no one else's, and `/datasets`, `/upload`, `/draw` and `list_user_datasets` all read and write the caller's own copy. The natural earth sets stay shared: they are reference data nobody uploads.

A tool argument naming a file is confined the same way, through `tool_input_path` and `tool_output_path` in [`src/core/utils.py`](../src/core/utils.py). Both layers call the one `layer_search_dirs()` and `allowed_roots()` there, so what a tool may open cannot drift from what a route may serve: the caller's own outputs, their own user_data, and the natural earth sets, and nothing else. `plan_workflow` and `run_workflow` rewrite each manifest `path` onto those same directories before geodukt sees it, because a manifest names `outputs/foo.gpkg` and the caller's file is `outputs/<caller>/foo.gpkg`. `geodukt serve --caller-root` does not add the caller's directory to a path. Where it is set, in the platform compose file and the AWS terraform, `/run` refuses a path outside the caller's directories under `outputs` and `user_data`, so it refuses the shared natural earth sets. `run_workflow` then tells the model to copy the set with `export_to_gpkg` and plan again. Without it geodukt opens a path as given. `pyqgis_api` runs `uri` through `tool_input_path`. An absolute path is refused rather than resolved, which is a deliberate break with what the tool schemas used to advertise: taking the basename instead would quietly open a different file than the one named. An output filename is one path component or it is refused, because trimming it to the basename would put two callers' different requests on one file.

The shared reference data those tools legitimately read is not an exemption. `geocode_place` and `population_raster_path` name their datasets in code rather than from an argument, which is why the tree root can be read for them at all: nothing a caller writes chooses the name. `population_raster_path` searches the caller's own two directories, then the tree root and its `population` directory. It stopped searching the `user_data` root when that became one directory per caller, because a file there is now either somebody's upload or a leftover from before the split rather than a place a deployment puts a shared raster. `run_qgis_algorithm` asks the algorithm what each parameter is, through `parameterDefinitions()`, and confines only the ones QGIS would open or write as a file. That is why its confinement runs after the QGIS initialisation rather than before it. QGIS also opens a `crs` or `extent` value as a layer when it is not a CRS or a rectangle, so those are accepted only as an authority code and as `xmin,xmax,ymin,ymax` with an optional `[EPSG:4326]`, and a `point` only as `x,y` in the same way. Everything else is a value and is passed on untouched, so a field calculator formula dividing one field by another stays a formula. A parameter that names layers inside a structure this tool cannot take apart, such as the layer list a dxf export takes, or a PROJ pipeline that can name grid files, is refused instead of passed on unchecked. So are `EXTRA`, `OPTIONS` and `CREATION_OPTIONS` on a `gdal:` algorithm: those are pasted into the command line GDAL is run with, and a token beginning with a hyphen is passed on unquoted, so a file named in one would arrive as arguments of its own rather than as a value anything here resolves. The same three names on a `native:` algorithm go to the raster writer and are left alone. Which algorithms run at all is an allowlist, `ALLOWED_ALGORITHM_IDS` in `qgis_session`, checked by `QgisSession.run`, which `run_qgis_algorithm` and `pyqgis_api` both call, and `list_qgis_algorithms` shows only that list. It holds vector and raster processing only: nothing that downloads, runs a script or a command, or reaches a database, and nothing that takes a QGIS expression, because the expression function `load_layer()` opens any URI, a URL included. No `gdal:` algorithm is on it, so the `gdal:` handling above only matters if one is added.

QGIS starts once per process. A `QgsApplication` can be built once: building another after `exitQgis()` dies with SIGSEGV, so while each QGIS tool owned its own init and teardown, whichever of them ran second killed the executor and every tool called after that reported it unreachable. [`src/core/qgis_session.py`](../src/core/qgis_session.py) builds the application on first use, bridges the system QGIS python paths onto `sys.path`, adds the native algorithm provider, initialises the processing plugin, and never calls `exitQgis`. A start that failed is remembered and re-raised, because retrying it would build the second application. It sits in core rather than beside the tools because the tool loader imports tool modules under a second package name and reloads them, so a session held there would exist once per import name.

## CORS is origin-listed once the gate is on

`cors_origins()` in [`server.py`](../src/api/server.py) reads `CORS_ORIGINS` as a comma-separated list. With `PLATFORM_JWT_SECRET` set the variable is required and `*` is refused, so a gated deployment cannot serve a wildcard to credentialed requests. The wildcard survives only under `GEOLANG_ALLOW_UNAUTHENTICATED`, which is the standalone stack.

## The `viewer_control` and `sql_query` tool surface

`viewer_control`'s `action` is a `Literal` over the single value `run`, so the tool names one entry of the catalogue the viewer sent and holds no list of action names of its own to drift from it. `sql_query` is not reachable that way. A `url` argument must be `http` or `https`, or a path under `/tiles/` on the viewer's origin with no backslash, percent escape, query, empty segment or dot segment. On the viewtopia side a command url only ever reaches `fetch()` and `Cesium3DTileset.fromUrl()`, never the DOM, so this check is the whole exposure.

`/mcp` no longer offers `sql_query` at all, so what is left is the `/chat` path, where the SQL's author and the browser running it are the same person. A tool module declares itself with `TOOL_RUNS_CALLER_CODE = True` and the MCP endpoint drops it from both the manifest and the call path.

The same declaration labels a workflow plan: every step of a `__PLAN__` payload carries `runs_caller_code`, so the approval panel marks a step that runs caller-written code instead of leaving it to the persona prose a model can ignore. Nothing is refused on that basis: geodukt's validator already rejects an operation it does not have, and where it cannot be consulted the label is what the user approves on.

`/mcp` takes a token minted by `POST /mcp/token` and marked with a private `geolang_use` claim. It stops at the tool boundary. It also keeps the minting token's role in a private claim, so an exchange cannot delegate an operation the source role could not perform. Each execution exchanges it for a JWT with the same subject, `token_use: "tool"`, no role, and an exact JSON `scope` array. The expiry is capped by both the source token and five minutes. Downstream services distinguish these from normal user JWTs, require exact scopes, and never fall back to a role on a marked tool token.

Still open, and viewer-side rather than here: DuckDB-WASM will fetch any domain the SQL names, so a `/chat` user's own agent can be talked into reading `http://attacker.example/leak` or an address on their corporate network. An allowlist of fetchable domains belongs in the viewer.

## What `run_workflow` requires before it executes

Two records, both keyed to the caller and to the digest of the confined manifest text, both in [`src/core/planned_manifests.py`](../src/core/planned_manifests.py): `plan_workflow` validated this text, and the user pressed approve on it. Without the first the model is told to plan; without the second it is told the user has not approved and to ask them rather than retry.

The press arrives at `POST /workflow/approve`, which the viewer's approve button posts before it posts the run. The route dispatches `approve_workflow`, a tool module that is not offered as a tool: `TOOL_APPROVAL_ROUTE_ONLY = True` keeps it out of `GET /tools`, out of `POST /tools/{name}` and out of `/mcp`, because sibyl posts whatever tool name the model emitted and the record of a person pressing a button must not be one of them. It is a tool module because the record has to land in the process that runs `plan_workflow` and `run_workflow`, which is the executor wherever one is configured.

`run_workflow` declares `TOOL_NEEDS_USER_APPROVAL = True`, which drops it from `/mcp` the way `TOOL_RUNS_CALLER_CODE` drops `sql_query`. An agent reaching that endpoint has no viewer to press approve in.

The approval is not a credential: it is a record in the process, so both routes still take the caller's own platform token. `platform_token_error` refuses an MCP-minted token, so a holder of one reaches none of `POST /tools/plan_workflow`, `POST /workflow/approve` or `POST /tools/run_workflow`, and an MCP client has no way to run `run_workflow`.

## A platform token is enough to run tool code

Not a defect to fix, a boundary to state. A platform token is enough to run tool code, and the escape hatches are what makes the agent useful: `geopandas_api` takes a `filter_query`, `run_qgis_algorithm` takes algorithm parameters, and every tool reads and writes under the caller's own directories in `outputs/` and `user_data/`. `attribute_filter_mask` parses `filter_query` into column comparisons and anything else is refused, and only the algorithms in `ALLOWED_ALGORITHM_IDS` run. Uploaded files and the remaining arguments still reach GDAL, QGIS and geopandas, and a memory bug in one of those lets a caller run other code in the process.

What a token holder who escapes a tool that way can reach depends on where the tool runs. With `GEOLANG_EXECUTOR_URL` unset it runs in the API process, with that process's privileges and `PLATFORM_JWT_SECRET`. With it set it runs in an executor worker, which has no signing secret, no service account and no model key. That worker still has `GEOLANG_EXECUTOR_SECRET`, the scoped token for its call, the `live_data/` and natural earth volumes, and the `outputs/` and `user_data/` volumes with every caller's directory on them. The platform compose file and the AWS terraform both allow it to connect to the internet, so it can copy every caller's files out.

The platform compose file drops all capabilities from the executor container and sets `no-new-privileges`. It has no `networks:` key and no egress rule, so a worker can open a connection to every service in that file, including `db`, `sibyl`, `agora`, `collecta` and `geolang-api`, none of which are named in the executor's environment. The natural earth volume is mounted read-write there, so a worker can overwrite reference data that every caller reads.

The AWS terraform also drops all capabilities and mounts natural earth read-only. The executor has the `untrusted_code` security group, whose egress is port 443 to any address, and DNS, EFS, port 3000 and port 8100 inside the VPC. The ingress rules narrow that to ptolemy, tiletopia, geokode, itinera, interiora and geoplumb on port 3000 and geodukt on port 8100. Agora's security group admits only the `session_callers` group, which the executor does not have, and the `untrusted_code` group has no egress rule for the RDS instances. The task role has only EFS client grants for the executor's volumes, and a worker can read that role's credentials.

Those limits are per container. Every worker in a container runs as one uid with the same volumes mounted, and none of the limits apply to the API process.

So the token is the security boundary on who runs tool code. A token holder who stays inside the tools cannot name another caller's file: such a path is refused by `tool_input_path`, `tool_output_path` and geodukt's `--caller-root`. A holder who escapes a tool is past those checks, and nothing else separates one caller's files from another's. The token should be scoped short, never committed, and rotated like an SSH key. Anything that hands one out, or accepts one from further away, is worth the same scrutiny as handing out shell access. A real sandbox is the precondition for a hosted deployment where callers are not already trusted.

## 🟡 Move route bodies into `APIRouter` modules (Phase B of the split)

`server.py` is 1574 lines, mostly route bodies. Reasonable next refactor:

```
src/api/
├── server.py            # app factory, lifespan, middleware, mount static — ~150 lines
├── routes/
│   ├── chat.py          # /chat/agui
│   ├── workflow.py      # /workflow/approve
│   ├── sessions.py      # /sessions/*, /models, /model/*
│   ├── datasets.py      # /datasets, /upload, /stats/*, /geojson/*
│   ├── outputs.py       # /outputs/*, /download/*
│   ├── share.py         # /share/*
│   ├── export.py        # /draw, /export-pdf, /export-png
│   └── debug.py         # /health, /debug/tools
```

The old blocker (a mutable `agent_id` global) is gone with the sibyl split, so the routes can move as-is. ~half a day of work.

## 🟡 Real health check

`GET /health` currently returns `{"status": "ok"}` regardless of whether sibyl is reachable. For load-balancer use, ping sibyl and return non-200 on failure. Keep a `/health/live` (always 200) vs `/health/ready` (dependency-aware) split.

## Published live layer data has a lifetime

A layer too large to carry inside a live document is written to `live_data/` and
served open by its token, so cleaning it up is this service's problem: agora
never says a layer or a document went away. Every publish does the cleaning, and
nothing schedules anything.

Each file is tagged with the document it was published into, and with the agent
subject when there was one. A publish then drops that document's files it no
longer references once they are a day old, and rejoins up to three other
documents it has files for to do the same to theirs.

A rejoin that agora refuses keeps every file, and only its exact "no such
document" deletes one. Today nothing produces that: agora has no deletion route,
and `members` cascades on document delete, so a rejoin to a document that went
away is refused as "not a member" instead, which is also what a plain member
removal looks like. Deleting on that would take out files a live document still
draws, so the branch stays pinned to the narrow reason and those files are left
to expiry below. It starts doing work if agora ever reports a document as gone.

A share link publishes with no subject to rejoin as, because agora keeps share
tokens hashed at rest and its session tokens embed the raw one, so persisting a
way back in would undo that. Those documents, and files written before tagging
existed, are covered by the last rule instead: a file expires 90 days after the
last fetch or the last time a document confirmed it. A viewer join fetches what
it draws, so use is what keeps a file alive. The accepted cost is that a
document untouched and unviewed for 90 days loses its oversized layers.

## 🟡 Add a request log

There's no access log on the FastAPI side. When a chat fails (LLM 429, tool exception, sibyl timeout) we currently have only stdout traceback. Add a small middleware that logs method, path, status, and duration per request.

## 🟡 Deduplicate tool input parsing

Many tools under [`src/agents/tools/`](../src/agents/tools/) parse semicolon-separated lists, pipe-delimited specs, or address strings ad-hoc. A shared `parse_semicolon_list`, `parse_layer_spec`, and `split_addresses` helper module, imported by the tools, would deduplicate ~30 LOC and prevent splitter divergence.

## 🟡 The PERSONA prompt overlaps with tool docstrings

The PERSONA constant is ~15 KB and embeds tool-routing instructions ("when the user mentions travel time, use `calculate_isochrones`…"). Many of these are also in the tool docstrings, which sibyl sends as the tool descriptions. The result is duplicated guidance — costs tokens every turn and risks divergence when a tool is updated but PERSONA isn't.

**Plan:** keep PERSONA narrow (role, output style, error-recovery rules) and push routing hints into tool docstrings. Audit by removing one routing rule at a time and verifying behaviour.
