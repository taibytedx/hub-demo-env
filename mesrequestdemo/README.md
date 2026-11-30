# MES request client (Restfox)

[Restfox](https://github.com/flawiddsouza/Restfox), a browser-based HTTP client, preloaded with the "HighByte Lab" workspace of MES requests for the Intelligence Hub REST Data Server. It plays the MES in the MES context and data quality demos.

## Setup

1. Make sure `mesrequestdemo/.env` exists (see the [root README](../README.md#prerequisites)).
2. Start the hub stack first; it creates `hubdemo_hbnet`.

The Hub side needs no setup on a freshly seeded hub stack: the central node's seed files enable the **REST Data Server** and contain the API key `mes` for user `nibbler` (expires 2027-11-19). Restfox's matching settings are committed in `restfox-data/hub-demo/_environments/Default.json`:

```json
{
    "hubUrl": "http://highbyteCentralNode:8885",
    "hubApiKey": "mes.TpmS9LFkBk+bfShxFYIbjE9X61OMM35f8/KQZv0Fj/Q="
}
```

The key only works against a Hub seeded from this repo. For a different Hub, create a key there and put it in `hubApiKey`.

## Running it

From `mesrequestdemo/`:

| Command | Result |
|---|---|
| `docker compose up -d --build` | Restfox joined to `hubdemo_hbnet` (via `COMPOSE_FILE` in `.env`). The first build takes a few minutes. |
| `docker compose -f compose.yml up -d --build` | Standalone, on its own network only |
| `docker compose down` | Stop it. The hub stack is unaffected. |

Open `http://localhost:4004`. A fresh browser opens the "HighByte Lab" workspace automatically.

Restfox sends requests from its container, not from the browser, so request URLs resolve on the container's networks: use hub service names such as `highbyteCentralNode`, not `localhost`.

## MES context demo

Shows Intelligence Hub taking requests from an MES (Restfox plays the MES) and adding that production context to the serialized parts coming from the [EUROMAP simulator](../euromap/README.md):

- order start / stop and mould change from the MES,
- a serialized part number every 3 seconds,
- late telemetry matched to the context that was valid at its event time,
- a missing end event flagged.

### One-time setup

1. Start the hub stack, `euromap/` and `mesrequestdemo/` (see the [root README](../README.md#quick-start)).
2. In the central Hub (`http://localhost:48885/central/config/`), import [../imports/mes_context.json](../imports/mes_context.json).
3. Open the input `em77_cycle_events` and click **Test Input**: cycle events should show `sourceName`, `time`, `receiveTime`, `jobName`, `jobCycleCounter` and `jobPartsCounter`. If they don't, select those fields in the input's event settings.

### Running it

Have three things on screen: Restfox (`http://localhost:4004`), the Hub inputs `mesctx_view_parts`, `mesctx_view_late_parts` and `mesctx_view_mes_events` (click **Test Input** to refresh), and the simulator log (`docker compose logs -f em77sim` in `euromap/`). A late part stays in `mesctx_view_late_parts` until ten newer late parts replace it; in `mesctx_view_parts` it scrolls out after about 30 s.

| Click in Restfox | Response | Show in `mesctx_view_parts` |
|---|---|---|
| **MES 1 - Order start PO-1001** | `State: RUNNING`, PO-1001, M-1028, `Flag` empty | A new part every 3 s: serial `IMM01-1001-000…`, order, product, material and lot, batch, mould M-1028, recipe, shift |
| **MES 2 - Mold change to M-1029** | `State: RUNNING`, PO-1001, M-1029 | Same order, mould now M-1029 |
| **MES 3 - Order stop PO-1001** | `State: STOPPED`, PO-1001 | New parts show `(no order)`. Within ~45 s a part arrives with `Late: yes`: made before the stop, delivered after it, and still labelled PO-1001 / M-1029, because it is matched at its event time |
| **MES 4 - Order start PO-1002** | `State: RUNNING`, PO-1002 | Parts carry PO-1002 |
| **MES 5 - Order start PO-1003 (PO-1002 never stopped)** | **HTTP 500**; the error body is the new context: `State: RUNNING`, PO-1003, **`Flag: MISSING_END_EVENT: order PO-1002 was never stopped`** | Parts carry PO-1003; the flag is also in `mesctx_view_mes_events` |

The response is the machine's new production context. An empty `Flag` means the event was applied without issues. A flagged order start is answered with an error (HTTP 500, the context as the error message) so the MES notices; the new context is stored all the same.

For step 3, the late part appears when the simulator log shows `holding back cycle …` shortly before you click **Order stop** (about one cycle in ten is held back). If none was held, click **MES 4** and **MES 3** again after the next `holding back` line.

`EventTime` is `"now"` in every request; a workspace pre-request script (`_.plugins.json`) replaces it with the current time before sending. Put a fixed ISO timestamp there to send a backdated MES event.

The Hub takes `EventTime` and `MachineId` as sent, as from a real MES: send `EventTime` as UTC ISO 8601 with milliseconds (`2026-11-19T15:55:44.407Z`), because the context lookup compares times as text. The Hub doesn't fill in its own time: in Hub 4.6.0 beta the current time inside expressions can be off by about a second between calls, which would put requests sent a second apart in the wrong order.

### What the import contains

| Item | Name | Purpose |
|---|---|---|
| REST endpoint | `/mes/production_context` | `POST /data/v2/mes/production_context` runs `MesCtx_MesRequests` and returns its result |
| Model | `MesCtx_MesRequest` | The MES request (EventType, EventTime, MachineId, order, product, material and lot, batch, mould, recipe, shift, serial prefix). The pipeline's first stage maps the REST body onto it |
| Model | `MesCtx_ProductionContext` | The machine's production context after an MES event: order fields, mould, `State` (`RUNNING` / `STOPPED`) and `Flag` (empty, or `MISSING_END_EVENT` / `MOLD_CHANGE_WITHOUT_ORDER` / `ORDER_STOP_WITHOUT_START`). One row per event in table `mes_context`; also the response to the MES |
| Pipeline | `MesCtx_MesRequests` | `MesRequest` (Model) → `CurrentContext` (Merge Read: the running order on the machine, if any) → `EventType` (Switch: `ORDER_START` / `MOLD_CHANGE` / `ORDER_STOP`) → `StartOrder` / `ChangeMold` / `StopOrder` (Model stages: fields are references to the request `event.value.*` or the running order `event.value.context[0].*`; only `State` and `Flag` are one-line expressions) → `Return` (response) + `StoreContext` (history). A flagged `StartOrder` also goes to `Switch` → `Error` |
| Model | `MesCtx_PartProducedEvent` | The cycle event as it arrives from OPC UA (`sourceName`, `time`, `receiveTime`, `message`, `jobName`, `jobCycleCounter`, `jobPartsCounter`, `partId`). Checked by the `ModelValidation` stage; extra fields fail validation |
| Model | `MesCtx_Part` | A serialized part with the context valid when it was made: serial number, machine job and cycle, event and arrival time, `Late` / `LateBySeconds`, order fields and mould. One row per part in table `part_context` |
| Pipeline | `MesCtx_PartContext` | `ModelValidation` (`MesCtx_PartProducedEvent`) → `Check_IMM_Num` (Switch: IMM_01 only) → `CheckLate` (Switch: arrived > 5 s after it happened) → `IsPart` (Switch: cycle events) → `ContextAtEventTime` (Merge Read: the order running at the part's event `time`) → `Part` (Model stage: references to the event `event.value.*` and the order `event.value.context[0].*`; serial number and late fields are one-line expressions) → `StorePart` + `WriteNew` (MQTT topic `MesCtx_PartContext/<machine>/Late/<yes\|no>`). `_ReplayIMM` / `_ReplayLate` (Sized Buffers, window 1, each followed by `_dearray1` / `_dearray2`, which unwrap `[0]`) are replay tooling and pass events through unchanged |
| Connection | `mesctx_context` | SQLite database `/usr/local/highbyte/appData/mesctx_context.db` (central node volume) |
| Connection | `mqtt` | The Hub's own MQTT broker (`localhost:1885`), for `WriteNew`. On a node without the broker enabled, `WriteNew` logs write errors; storing the parts is not affected |
| Input | `em77_cycle_events` | OPC UA events from the simulator (`Server`, `i=2253`, connection `euromap`) |
| Input | `mesctx_context_at` | The order running on a machine at a given time: the latest `mes_context` row at or before that time, returned only if its `State` is `RUNNING` (no row = no order running). Used by both pipelines |
| Inputs | `mesctx_view_parts`, `mesctx_view_late_parts`, `mesctx_view_mes_events` | For the demo, on `IMM_01`: the last 10 parts, the last 10 late parts (`MadeAt` vs `ArrivedAt`), the last 10 MES events. Part rows include `MachineJob` and `MachineCycle`, which match the simulator log lines (`holding back cycle 135 of JOB-01-0052`) |

The context history is append-only: the context at time T is the latest MES event for the machine at or before T. That is why a late part still lands in the order and mould that were active when it was made.

No setup is needed for the database. The SQLite file is created on first use, and each table is created by the first row its write stage stores (`createOption: create_and_update`; new attributes become new columns). On a new runtime the lookups fail until `mes_context` exists. Both Merge Reads treat a failed read as "no order running": the event continues unchanged, so the first part and the first MES request still reach their write stages and create `part_context` and `mes_context`. Until then, the `mesctx_view_*` inputs return an error.

## Other requests

The workspace is [restfox-data/hub-demo/](restfox-data/hub-demo/), bind-mounted into the container at `/app/data/hub-demo`. Edits made in the UI are written straight back to these files.

| Request | Call | Purpose |
|---|---|---|
| 01 Send test payload to inspector | `POST http://webhook-inspector:55555/hub-test` | From an earlier setup; there is no `webhook-inspector` service in this repo |
| 03 Hub REST Data Server - read | `GET {{hubUrl}}/data/v1/pipelines` | Lists pipelines callable over the v1 pipeline API (the MES context endpoint is v2, so it isn't listed) |

All Hub requests authenticate with `Bearer {{hubApiKey}}` from the `Default` environment.

## How the image is built

The [Dockerfile](Dockerfile) clones upstream Restfox at a pinned commit (`RESTFOX_COMMIT`), applies the patches in [restfox-patch/](restfox-patch/), and builds the web-standalone app. `preload-workspace.patch` makes a fresh browser open the file workspace at `/app/data/hub-demo` instead of an empty "My Collection".

To change the patch, work in a local clone (`git clone https://github.com/flawiddsouza/Restfox.git restfox-src`, which is git-ignored), check out the same commit, edit, then `git diff > ../restfox-patch/preload-workspace.patch` and rebuild with `docker compose build`.
