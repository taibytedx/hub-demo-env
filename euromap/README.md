# EUROMAP 77 simulator

A Python [asyncua](https://github.com/FreeOpcUa/opcua-asyncio) OPC UA server that simulates injection moulding machines. It loads the official OPC Foundation nodesets (DI, PlasticsRubber GeneralTypes 1.02 / EUROMAP 83, IMM2MES 1.01 / EUROMAP 77) and creates `MACHINE_COUNT` instances of `IMM_MES_InterfaceType` under `Objects` (`IMM_01`, `IMM_02`, …).

## Setup

1. Download the three nodeset files into `em77sim/nodesets/` (script in [em77sim/nodesets/README.md](em77sim/nodesets/README.md)).
2. Make sure `euromap/.env` exists (see the [root README](../README.md#prerequisites)).
3. Start the hub stack first; it creates `hubdemo_hbnet`.

## Running it

Always run these from `euromap/`:

| Command | Result |
|---|---|
| `docker compose up -d --build` | Simulator joined to `hubdemo_hbnet`. `.env` sets `COMPOSE_FILE` to load both compose files. |
| `docker compose -f compose.yml up -d --build` | Standalone, on its own network only. Use this to browse it with UaExpert at `opc.tcp://localhost:4840/em77/`. |
| `docker compose up -d --build --force-recreate` | Use after changing `server.py`: a plain `up --build` sometimes leaves the old container running. |
| `docker compose logs -f em77sim` | Follow the simulator log |
| `docker compose down` | Stop the simulator. The hub stack is unaffected. |

An explicit `-f` overrides `COMPOSE_FILE`. If you start it with `-f compose.yml`, it will **not** be on the hub network until you run a plain `docker compose up -d` again. To check which networks it's on:

```bash
docker inspect euromap-em77sim-1 --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}'
```

To join a different hub stack, set `HUB_NETWORK` (default `hubdemo_hbnet`) in `.env`.

## Endpoints

| From | Endpoint |
|---|---|
| Intelligence Hub nodes on `hubdemo_hbnet` | `opc.tcp://em77sim:4840/em77/` |
| Host (UaExpert etc.) | `opc.tcp://localhost:4840/em77/` |

Security is None with anonymous login. Machine node IDs are fixed strings, such as `ns=5;s=IMM_01` and `ns=5;s=IMM_01.Jobs.ActiveJobValues.JobCycleCounter`. The namespace URI is `urn:highbyte:demo:em77sim`.

For a full branch read of a machine in Intelligence Hub, set **Max Branch Depth** to at least 3. `Jobs/ActiveJobValues/...` is three levels below `IMM_01`.

## Simulated behaviour

Each machine runs a job lifecycle:

1. **Setup:** `MachineMode` SETUP (4), `JobStatus` SET_UP_ACTIVE (2), `ProductionStatus` START_UP (2) for `SETUP_CYCLES` cycles. The job details are filled in from four sample products: name, product, material, mould, customer, cavities and targets. `ActiveProductionDatasetStatus/Information` is filled in for the job's dataset.
2. **Production:** AUTOMATIC (1), JOB_IN_PRODUCTION (6), PRODUCTION (4). Each cycle makes one part per cavity, with `SCRAP_RATE` bad parts. It updates the job, box and machine counters, test samples, `BoxId`, `LastPartId`, and last and average cycle times.
3. **Interruptions:** with probability `DOWNTIME_CHANCE` per cycle, the machine goes to MANUAL (3), JOB_INTERRUPTED (7), NO_PRODUCTION (1) for 3–12 cycles. `StandstillReasonId` and `StandstillMessage` (Id, text, classification, severity) are set to one of `MATERIAL_SHORTAGE`, `MOULD_CLEANING`, `QUALITY_CHECK` or `OPERATOR_BREAK`, and cleared on resume.
4. **Job end:** after `JOB_PARTS` good parts, `JobStatus` becomes JOB_FINISHED (8) and the next job is set up.

Static values are filled in at startup so a validation against `IMM_MES_InterfaceType` finds no nulls: machine identification, `ComponentName`, `SupportedLogbookEvents` (`[4, 5, 8]`), `PageDirectory`, the list of `StandstillReasons`, and `ClientProcessingTimeout`.

Times such as `CycleTime` and `AverageCycleTime` use the OPC UA `Duration` type, a Double in **milliseconds**.

Not simulated: moulds, injection units, temperature zones, process values, energy, and the MES methods (`StartJob`, `SetCyclicJobData`, …). These nodes exist but stay empty or do nothing.

## Events

Every event is emitted on the machine object and on the `Server` object (`i=2253`). Subscribe on `i=2253` to receive events from all machines, or on `ns=5;s=IMM_01` for one machine.

| Event type | NodeId | When | Main fields |
|---|---|---|---|
| CycleParametersEventType | `ns=3;i=1038` | every production cycle | JobName, PartId, CycleQuality (0 good / 1 bad / 2 test sample), CycleTime, AverageCycleTime, job/box/machine counters, BoxId, CurrentLotName, JobStatus |
| MachineModeChangeLogType | `ns=3;i=1014` | MachineMode changes | OldMachineMode, NewMachineMode, EventOriginator, JobCycleCounter |
| ProductionStatusChangeLogType | `ns=3;i=1044` | ProductionStatus changes | OldProductionStatus, NewProductionStatus |
| StandstillReasonLogType | `ns=3;i=1013` | interruptions | StandstillReasonId |

All events also include `SourceName` (`IMM_01`, …), `Time`, `ReceiveTime`, `Message` and `Severity` (100 cycle, 200 status change, 300 standstill). `ns=3` is the GeneralTypes namespace (`http://opcfoundation.org/UA/PlasticsRubber/GeneralTypes/`). It stays the same as long as the nodeset files don't change.

### Late telemetry

With probability `LATE_EVENT_CHANCE`, a cycle event is held back and delivered `LATE_EVENT_DELAY` seconds later. A late event:

- keeps its original `Time` (when the cycle happened); `ReceiveTime` is when it was actually sent,
- arrives after newer cycle events,
- has `(late)` at the end of its `Message`.

The simulator logs both steps (`holding back cycle 11 …` and `delivering late cycle 11 … (event time …)`). With the defaults (0.1, 45 s) and 3 s cycles, expect a late event on `IMM_01` about every 30 s. The 45 s delay leaves time to send an MES context change (for example `ORDER_STOP` from [mesrequestdemo](../mesrequestdemo/README.md)) while a cycle is held, to show it being matched to the earlier context by its event time.

## Multi-site demo: three sites, three naming rules

For the multi-site rollout demo, the one server plays three sites, each with one machine. Only Site A has a EUROMAP 77 machine; every EUROMAP 77 machine exposes the same structure. Sites B and C stand for machines without EUROMAP 77 (older presses, or vendors that don't support it), read through a PLC or SCADA system that names tags by local rules. All three map onto the company's own standard model in Intelligence Hub; only the mapping differs per site.

| | Site A | Site B | Site C |
|---|---|---|---|
| Machine | `IMM_01` | `IMM_02` | `IMM_03` |
| Naming rule | EUROMAP 77 standard | Flat PLC tag list, line prefix | Plant / shop / press hierarchy |
| Path (under `Objects`) | `IMM_01/...` | `SiteB/` | `SiteC/Plant_C/Molding_Shop/Press_03/` |
| Machine mode | `MachineStatus/MachineMode`: EUROMAP enum (1 automatic, 3 manual, 4 setup) | `L2_IMM02_State` (Int16): vendor code 1 auto, 2 manual, 3 setup, 0 off | `State` (String): `Auto`, `Hand`, `Changeover`, `Idle` |
| Producing | `MachineMESStatus/ProductionControl/ProductionStatus`: enum (4 = production) | `L2_IMM02_Run` (Boolean) | `InProduction` (Boolean) |
| Last cycle time | `Jobs/ActiveJobValues/LastCycleTime`: Duration, ms | `L2_IMM02_CycTime_ms` (Int32): ms | `CycleTime_ds` (Int32): tenths of a second |
| Average cycle time | `Jobs/ActiveJobValues/AverageCycleTime`: Duration, ms | `L2_IMM02_AvgCycTime_ms` (Int32): ms | `AvgCycleTime_ds` (Int32): tenths of a second |
| Parts counter | `Jobs/ActiveJobValues/JobPartsCounter` | `L2_IMM02_PartCnt` (Int32) | `PieceCount` (Int32) |
| Job | `Jobs/ActiveJob/JobName` | `L2_IMM02_Job` (String) | `WorkOrder` (String) |

Node IDs are strings in the same namespace (`urn:highbyte:demo:em77sim`, `ns=5`): `ns=5;s=SiteB.L2_IMM02_State`, `ns=5;s=SiteC.Press_03.State`, and so on. The Site B and C tags are copies of `IMM_02` / `IMM_03` values, refreshed every cycle; those machines also keep their EUROMAP 77 interface.

## Settings

Environment variables in [compose.yml](compose.yml). After changing one, run `docker compose up -d`.

| Variable | Default | Meaning |
|---|---|---|
| `MACHINE_COUNT` | 3 | Number of machines (the multi-site demo needs 3: one per site) |
| `SITE_VIEWS` | 1 | `1` also exposes IMM_02 / IMM_03 under the Site B / Site C naming rules (see [multi-site demo sites](#multi-site-demo-three-sites-three-naming-rules)); `0` turns it off |
| `CYCLE_SECONDS` | 3 | Cycle time (a part every 3 s for the MES context demo) |
| `SCRAP_RATE` | 0.03 | Probability that a part is bad |
| `DOWNTIME_CHANCE` | 0.02 | Per-cycle probability of an interruption |
| `JOB_PARTS` | 500 | Good parts per job |
| `BOX_PARTS` | 50 | Parts per box |
| `SETUP_CYCLES` | 3 | Cycles in setup at the start of each job |
| `TEST_SAMPLE_EVERY` | 50 | One test sample every N cycles |
| `LATE_EVENT_CHANCE` | 0.1 | Probability that a cycle event is delivered late; `0` turns it off |
| `LATE_EVENT_DELAY` | 45 | Seconds a late event is held back |
| `LEGACY_TYPE_DICTIONARIES` | 0 | `1` keeps the nodesets' legacy binary type dictionaries (see below) |
| `TRACE_REQUESTS` | 0 | `1` logs every client Read and Browse (diagnostics); set it as a shell variable: `TRACE_REQUESTS=1 docker compose up -d` |
| `LOG_LEVEL` | INFO | `DEBUG` lists every variable and shows asyncua's nodeset import warnings |

To see events quickly while configuring inputs, lower `CYCLE_SECONDS` or raise `DOWNTIME_CHANCE` / `LATE_EVENT_CHANCE`.

## Intelligence Hub notes

**Use Hub 4.6.0 or later.** The machine data includes EUROMAP structure types (`StandstillReasons`, `PageDirectory`, `ActiveProductionDatasetStatus/Information`, …). Hub 4.5.x decodes structures only from legacy binary type dictionaries. The dictionaries shipped in these nodesets don't produce working decoders in the Hub: reads fail with `no codec registered for encodingId=ns=3;i=5004` and the values are dropped from branch reads. Hub 4.6.0 can also decode from OPC UA 1.04 DataTypeDefinitions, but prefers a dictionary when one exists. So the simulator removes the legacy dictionaries at startup (`LEGACY_TYPE_DICTIONARIES: 0`) and the Hub uses the DataTypeDefinitions.

**Model import (4.6.0 beta):** the Hub's OPC UA nodeset model import maps attributes with a structure DataType (and subtypes like `Duration`, `UtcTime`, `LocaleId`) to `Int32`, and creates no models for the structures. A Model Validation against `IMM_MES_InterfaceType` then fails on `PageDirectory`, `TimeZoneOffset`, `StandstillReasons` and `Information`. After importing the nodesets, import [../imports/euromap_struct_models_fix.json](../imports/euromap_struct_models_fix.json). It adds the four structure models and points those attributes at them; everything else stays as the importer generated it.

## Implementation notes

`em77sim/server.py` works around these issues in the nodesets and in asyncua:

- **DI 1.05:** contains `DesignToolOnly` template nodes with no parent, which asyncua can't import. The server removes them before importing.
- **GeneralTypes 1.02:** defines `EngineeringUnits` twice under one parent. The import runs in non-strict mode and skips the duplicate.
- **Empty event fields:** asyncua derives event field types from default values, which made fields like `StandstillReasonId` always null. The server reads the types from the type definitions instead.
- **IndexRange:** asyncua 1.1 ignores `IndexRange` on Read and returns the full value. The server patches Read to honour it, as OPC UA Part 4 requires.
- **Legacy type dictionaries:** removed by default; with `LEGACY_TYPE_DICTIONARIES: 1` they are kept, with `opc:CharArray` fields rewritten as `opc:String` (same wire encoding).
