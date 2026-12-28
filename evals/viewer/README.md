# Viewer eval fixtures

`snapshot.json` and `catalogue.json` are copies of the two halves of the AG-UI `state` the viewer sends with every chat message. Refresh them from viewtopia rather than editing them here. From the viewtopia checkout:

```
UPDATE_VIEWER_SNAPSHOT=1 pnpm exec vitest run tests/unit/viewer-snapshot.test.ts
UPDATE_ACTION_CATALOGUE=1 pnpm exec vitest run tests/unit/actions-catalogue.test.ts
cp tests/unit/fixtures/viewer-snapshot.json ../geolang/evals/viewer/snapshot.json
cp tests/unit/fixtures/action-catalogue.json ../geolang/evals/viewer/catalogue.json
```

`reads_results.json` is written here, not copied. It holds what each `[reads]` action answers, since the harness runs no viewer. A run sends that text back as the next user message, the way the viewer does, so the model is scored on the same conversation. Every catalogue entry marked `reads` needs an entry.

Run the eval with `python -m evals.viewer_runner --repeat 3` from the geolang root. One run is a poor estimate of a score.

A task scores `viewer_control` calls unless it has a top-level `tool` field. Then `expect.action` is that tool's `action` argument, left out for a tool that has none, and `expect.args` are its other arguments. `raster_op` takes its `settings` as JSON text, and each expected setting is one check.

Tasks with `needs_eval_duplex = true` ask about `eval-duplex.ifc`. Before a live run that includes one, the runner calls `upload-eval-duplex.sh`. The script reuses a finished asset of that name the eval's token can read, or uploads the file and waits for tiling, then checks the asset has six doors. It reaches tiletopia at `NL_EVAL_TILETOPIA`, `http://localhost:3100` by default. Uploads need the editor role, so a token given in `NL_EVAL_TOKEN` must carry `"role": "editor"`. One minted from `PLATFORM_JWT_SECRET` does.

An `ids` argument scores as a set: any order passes, and a missing, extra or repeated id fails. A live run turns an element action's `filter` into ids the way the viewer does, through tiletopia's `GET /v1/assets/{id}/elements` on the uploaded asset, keeping elements that have a location. The ids go into the recorded call, so a replay makes no request. A filter sent with `ids` or `clear` is refused as the viewer refuses it. A resolution request that fails, or a filter in a task with no upload, fails the task.

`eval-duplex.ifc` is written by `uv run evals/viewer/make-eval-duplex.py`, which gives the same bytes on every run. Its GlobalIds are fixed in the file, which is how tasks 86 and 88 check the ids a query found. It has three storeys, `Level 1`, `Level 2` and `Level 3`, in millimetres:

| Storey | Doors, with `Pset_DoorCommon.FireRating` | Walls, with `Qto_WallBaseQuantities.Length` |
| - | - | - |
| Level 1 | `1EvalDoorL1Fire0000001` EI30, `1EvalDoorL1Open0000001` no rating | 5000, 5000, 4000, 4000 |
| Level 2 | `1EvalDoorL2Open0000001` no rating | 6000, 6000 |
| Level 3 | `1EvalDoorL3Fire0000001` EI60, `1EvalDoorL3Fire0000002` EI30, `1EvalDoorL3Open0000001` no rating | 3000, 3000, 3000, and one wall with no quantity set |

Doors are `IfcDoor`. One wall per storey is `IfcWallStandardCase`, the rest `IfcWall`, so a filter on `IfcWall` alone misses them.

`--record evals/viewer/recordings/<name>.json` writes the tool calls each task drew, with the pass or fail each one earned. `--replay evals/viewer/recordings/<name>.json` scores those calls against the current tasks and snapshot without asking a model, so it needs neither sibyl nor the network and prints the same report a live run prints. `tests/test_viewer_replay.py` replays `recordings/grok-2026-08-29.json` and fails when any recorded score changes, which makes the eval a CI gate.
