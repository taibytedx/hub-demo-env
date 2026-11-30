# Data quality test server

An OPC UA server ([dq_test_server.py](dq_test_server.py), Python asyncua) that injects data quality faults on a repeating 120-second cycle, so a pipeline's checks can be watched catching them. Each tag exercises one check.

## Setup

1. Make sure `dataqualitydemo/.env` exists (see the [root README](../README.md#prerequisites)).
2. Start the hub stack first; it creates `hubdemo_hbnet`.

## Running it

From `dataqualitydemo/`:

| Command | Result |
|---|---|
| `docker compose up -d --build` | Server joined to `hubdemo_hbnet` (via `COMPOSE_FILE` in `.env`) |
| `docker compose -f compose.yml up -d --build` | Standalone, on its own network only |
| `docker compose logs -f dqtest` | Follow the log; it prints every tag's NodeId at startup |
| `docker compose down` | Stop it. The hub stack is unaffected. |

## Endpoints

| From | Endpoint |
|---|---|
| Intelligence Hub nodes on `hubdemo_hbnet` | `opc.tcp://dqtest:4840/dqtest/` |
| Host (UaExpert etc.) | `opc.tcp://localhost:4841/dqtest/` |

The host port is 4841 because the EUROMAP simulator already publishes 4840. Security is None with anonymous login. The namespace URI is `urn:dqtest`.

## Tags

All tags are Doubles under `Objects/DQTest`, around 40–60 when normal. Times are positions in the 120 s cycle.

| Tag | NodeId | Fault |
|---|---|---|
| `Quality` | `ns=2;i=2` | Status steps Good → UncertainLastUsableValue → BadSensorFailure → BadCommunicationError, 15 s each |
| `Format` | `ns=2;i=3` | NaN at 20 s, +Infinity at 40 s, sentinel `-9999` at 60 s (2 s each) |
| `Range` | `ns=2;i=4` | ~150 (above a 0–100 limit) at 30–35 s, ~-20 (below it) at 90–95 s |
| `RateOfChange` | `ns=2;i=5` | One-sample +80 spike at 25 s; steep ramp of 8 units/s at 70–80 s |
| `Frozen` | `ns=2;i=6` | Same value with advancing timestamps at 45–75 s |
| `Gap` | `ns=2;i=7` | No updates at all at 50–80 s (missing signal / watchdog) |
| `Duplicate` | `ns=2;i=8` | Identical value and source timestamp rewritten every second at 100–110 s |
| `Normal` | `ns=2;i=9` | Control signal, no faults |

For a data quality incident demo: `Gap` is the missing signal for a watchdog, and `Range` is the out-of-range value. Missing production context comes from the MES side (`CONTEXT_CLEAR` in [mesrequestdemo](../mesrequestdemo/README.md)).

## Using it in Intelligence Hub

Create an OPC UA connection to `opc.tcp://dqtest:4840/dqtest/`. [../imports/data_quality_project.json](../imports/data_quality_project.json) contains a data quality project from another environment; its connections point at external hosts, so repoint them at `dqtest` after importing.
