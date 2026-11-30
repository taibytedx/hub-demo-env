# hub-demo-env

General-purpose local Docker Compose environment for demonstrating HighByte Intelligence Hub with simulated plant-floor and MES sources. It has four independent stacks:

| Folder | Compose project | Contents | Docs |
|---|---|---|---|
| repo root | `hubdemo` | Intelligence Hub central, remote, staging and MQTT nodes behind a Caddy reverse proxy, plus optional Postgres and Grafana/OTel (LGTM) | this file |
| [euromap/](euromap/) | `euromap` | EUROMAP 77 (OPC 40077) OPC UA server simulating injection moulding machines, with events and late telemetry | [euromap/README.md](euromap/README.md) |
| [dataqualitydemo/](dataqualitydemo/) | `dataqualitydemo` | OPC UA server that injects data quality faults (bad quality, NaN, out of range, frozen, gaps, duplicates) | [dataqualitydemo/README.md](dataqualitydemo/README.md) |
| [mesrequestdemo/](mesrequestdemo/) | `mesrequestdemo` | Restfox HTTP client preloaded with MES requests for the Hub's REST Data Server | [mesrequestdemo/README.md](mesrequestdemo/README.md) |

The stacks are decoupled: no compose file references another. Each simulator stack joins the hub stack's `hubdemo_hbnet` network from its own side, through its `compose.join-hub.yml`, so the hub's [compose.yml](compose.yml) needs no changes. **Run each stack from its own folder.** Every compose file sets its project name, so network and volume names stay the same whatever the clone folder is called.

## Getting the repo

```bash
git clone <repo-url> hub-demo-env
cd hub-demo-env
```

Then create `.env` in the repo root (see [Prerequisites](#prerequisites)).

## Layout

```
hub-demo-env/
├── compose.yml                 hub stack (project "hubdemo")
├── .env                        IMAGE_VERSION, DOMAIN (you create it; not committed)
├── Caddyfile                   reverse proxy routes
├── seedCentral/                initial app data for the central node
├── seedRemote/                 initial app data for remote/staging/MQTT nodes
├── seedSites/                  per-node System Variables for remote1–3 (multi-site demo sites A–C)
├── imports/                    Intelligence Hub project imports (see "Hub imports" below)
├── euromap/                    EUROMAP 77 simulator stack
├── dataqualitydemo/            data quality fault server stack
└── mesrequestdemo/             Restfox MES request client stack
```

Each simulator stack has the same files: `compose.yml` (standalone), `compose.join-hub.yml` (adds `hubdemo_hbnet`) and `.env` (sets `COMPOSE_FILE` so a plain `docker compose up` loads both).

## Prerequisites

- Docker with Docker Compose v2.
- Intelligence Hub **4.6.0 or later**. Older versions can't decode the EUROMAP 77 structure types (see [euromap/README.md](euromap/README.md#intelligence-hub-notes)).
- `.env` in the repo root:

  ```
  IMAGE_VERSION=<registry>/<image>:<tag>
  DOMAIN=<host name used for the Grafana root URL>
  ```

- In each simulator folder (`euromap/`, `dataqualitydemo/`, `mesrequestdemo/`), a `.env` so a plain `docker compose up` joins the hub network:

  ```
  COMPOSE_FILE=compose.yml:compose.join-hub.yml
  COMPOSE_PATH_SEPARATOR=:
  #HUB_NETWORK=hubdemo_hbnet
  ```

- Stack-specific setup (nodeset files, Restfox environment): see each stack's README.

## Quick start

```bash
# 1. Hub stack, from the repo root
docker compose --profile init up -d initCentralHub   # first time only: seed node app data
docker compose up -d

# 2. Simulators, each from its own folder (start the hub first; it creates hubdemo_hbnet)
cd euromap         && docker compose up -d --build && cd ..
cd dataqualitydemo && docker compose up -d --build && cd ..
cd mesrequestdemo  && docker compose up -d --build && cd ..
```

Open the hub at `http://localhost:48885/central/config/` and log in with `administrator` / `highbyte`.

| Stack | From Intelligence Hub (on `hubdemo_hbnet`) | From the host |
|---|---|---|
| EUROMAP 77 simulator | `opc.tcp://em77sim:4840/em77/` | `opc.tcp://localhost:4840/em77/` |
| Data quality server | `opc.tcp://dqtest:4840/dqtest/` | `opc.tcp://localhost:4841/dqtest/` |
| Restfox | — | `http://localhost:4004` |
| Hub REST Data Server (central) | `http://highbyteCentralNode:8885` | via Caddy: `http://localhost:48885/central/data/...` |

## Hub stack (repo root)

### Services

| Service | Purpose | Profile |
|---|---|---|
| `caddy` | Reverse proxy on host port `48885` | default |
| `highbyteCentralNode` | Central Intelligence Hub node | default |
| `highbyteRemote1Node` | Remote node 1 | default |
| `highbyteRemote2Node` | Remote node 2 | default |
| `highbyteRemote3Node` | Remote node 3 | default |
| `highbyteStagingNode` | Staging node | default |
| `highbyteMqtt` | MQTT node; also published directly on host ports `48883` (UI) and `1888` (MQTT) | default |
| `initCentralHub` | Seeds node app-data volumes from `seedCentral`/`seedRemote` if not already present | `init` |
| `resetCentralHub` | **Force**-reseeds central, remote1–3 and staging app data, overwriting current config | `reset` |
| `postgres` | Optional Postgres database (`testdb`, `highbyte` / `password`) | `optional`, `postgres` |
| `lgtm` | Optional Grafana/OTel observability stack | `optional`, `otel` |

`highbyteRemote1Node`–`highbyteRemote3Node`, `highbyteStagingNode` and `highbyteMqtt` all `extends` `highbyteCentralNode`. They inherit its image, environment, networks and healthcheck.

### Seeding

`docker compose --profile init up -d initCentralHub` copies:

- **Central node:** `intelligencehub-configuration.json`, which defines the `sandboxgrp` network group and its link token (`highbyte`), plus `intelligencehub-settings.json` and `intelligencehub-users.json`. The settings enable the REST Data Server (port 8885, login and API-key authentication) and the built-in MQTT broker (1885 MQTT, 1886 MQTT over WebSocket, anonymous allowed; reachable on the hub networks, not published to the host). The users file contains the API keys `mes` and `mesref` for `nibbler`, which [mesrequestdemo](mesrequestdemo/README.md) uses. These are demo credentials, local to this deployment.
- **Remote1–3, staging and MQTT nodes:** `intelligencehub-remoteconfig.json`, which points the node at the central node's websocket (`ws://highbyteCentralNode:45245/websocket`) and joins `sandboxgrp` with the same token, plus their own `intelligencehub-users.json` (with the same API keys as central).
- **Remote1–3 System Variables:** `seedSites/remote<n>/intelligencehub-systemvariables.json`, the values that differ per multi-site demo site: `site` = `A` / `B` / `C` and `machineId` = `IMM_01` / `IMM_02` / `IMM_03`. Copied only when the node has no System Variables file yet, so values changed in the UI are kept (`resetCentralHub` overwrites them). The Hub reads the file at startup: after copying it into a running node, restart that node.

Each node is only seeded if it has no configuration yet. All seeded nodes have the `administrator` / `highbyte` and `nibbler` / `highbyte` logins.

### Routes

Everything goes through Caddy at `http://localhost:48885`:

| Path | Routes to |
|---|---|
| `/central/config/` | Central node UI (`:45245`) |
| `/central/mcp*`, `/central/i3x*`, `/central/data*` | Central node API (`:8885`, prefix stripped) |
| `/remote1/config/` | Remote node 1 UI |
| `/remote1/mcp*`, `/remote1/i3x*`, `/remote1/data*` | Remote node 1 API |
| `/remote2/config/` | Remote node 2 UI |
| `/remote2/mcp*`, `/remote2/i3x*`, `/remote2/data*` | Remote node 2 API |
| `/remote3/config/` | Remote node 3 UI |
| `/remote3/mcp*`, `/remote3/i3x*`, `/remote3/data*` | Remote node 3 API |
| `/staging/config/` | Staging node UI |
| `/staging/mcp*`, `/staging/i3x*`, `/staging/data*` | Staging node API |
| `/hbmqtt/` | MQTT node (`:1886`, streaming, no timeout) |
| `/lgtm/` | Grafana (when `lgtm` is running) |

The `/central`, `/remote1`–`/remote3` and `/staging` blocks in [Caddyfile](Caddyfile) follow the same pattern. API subpaths go to `:8885` with the prefix stripped. The bare `/config` path redirects to `/config/`, and everything under `/config/*` goes to the `:45245` UI.

The `:8885` routes only work on nodes with the **REST Data Server** enabled. The central node's seed enables it; the remote and staging nodes don't.

### Optional services

```bash
docker compose --profile optional up -d            # Postgres + LGTM with the core stack
docker compose --profile postgres up -d postgres   # just Postgres
docker compose --profile otel up -d lgtm           # just LGTM
```

### Resetting node data

```bash
docker compose --profile reset up -d resetCentralHub
```

This **discards any configuration changes** made in the central, remote1 and staging nodes. The MQTT node is not reset.

### Networks

Compose prefixes network names with the project name, so `hbnet` exists as `hubdemo_hbnet`.

| Network | Members |
|---|---|
| `hubdemo_hbnet` | Caddy, all Highbyte nodes, and when joined: `em77sim`, `dqtest`, `restfox` |
| `hubdemo_pgnet` | Caddy, Highbyte nodes, Postgres |
| `hubdemo_otelnet` | Caddy, Highbyte nodes, LGTM |
| `hubdemo_mqttnet` | Caddy, Highbyte nodes |

## Hub imports

Project files in [imports/](imports/) to import into Intelligence Hub:

| File | Contents |
|---|---|
| `euromap_struct_models_fix.json` | Corrections to apply **after** importing the nodesets with the Hub 4.6.0 OPC UA model import, which maps structure types to `Int32`. See [euromap/README.md](euromap/README.md#intelligence-hub-notes). |
| `euromap_validate.json` | Pipeline `validate_euromapp7`: Model Validation of a branch read against `IMM_MES_InterfaceType`. |
| `mes_context.json` | MES context demo (MES requests + part contextualization): connections `mesctx_context` (SQLite) and `mqtt`, REST endpoint `/mes/production_context`, pipelines `MesCtx_MesRequests` and `MesCtx_PartContext`, and the view inputs. See [mesrequestdemo/README.md](mesrequestdemo/README.md#mes-context-demo). Built for Hub 4.6.0. |
| `multisite_model_v1.json`, `multisite_model_v2.json` | Multi-site demo: the approved model `IMM_Status` (tag `MultiSite_Model`), before and after the rollout change (v2 adds `AverageCycleTime_s`). Imported on Central only. See [Multi-site rollout demo](#multi-site-rollout-demo). |
| `multisite_site_a.json`, `multisite_site_b.json`, `multisite_site_c.json` | Multi-site demo: each site's own mapping (tag `MultiSite_Local`): an OPC UA connection, its inputs and the instance `IMM_Status`. Imported on the matching site Hub. |
| `data_quality_project.json` | Data quality project (models, functions, lookup map and pipelines) built in another environment. Its connections `opc` and `sql` use placeholder hosts (`opcua-host`, `sqlserver-host`); repoint them at your own sources, or at `dqtest`, to use it here. |

### Multi-site rollout demo

Only the model is shared. Central owns the approved model `IMM_Status` and syncs it to the sites. Each site maps its own machine names onto the model with its own instance; instances are never synced.

| Site | Hub | Machine and naming rule | Connection (in `multisite_site_*.json`) |
|---|---|---|---|
| A | `highbyteRemote1Node` | `IMM_01`, EUROMAP 77 standard | `site_a_imm` |
| B | `highbyteRemote2Node` | `IMM_02` through a PLC: flat tags, vendor codes, milliseconds | `site_b_plc` |
| C | `highbyteRemote3Node` | `IMM_03` through SCADA: hierarchical names, text states, tenths of a second | `site_c_scada` |

All three connections read the EUROMAP simulator (`em77sim:4840`); see [euromap/README.md](euromap/README.md#multi-site-demo-three-sites-three-naming-rules) for the tags. The instances use the same name, `IMM_Status`, on every site.

**Setup**

1. On Central, import `multisite_model_v1.json`.
2. In Central, **Project → Sync** the tag `MultiSite_Model` to each site. Sync by tag only: a full-project sync could overwrite what the sites created themselves.
3. Check each site Hub's System Variables (**Settings → Variables**, or from Central's Hub view): `site` = `A` / `B` / `C` and `machineId` = `IMM_01` / `IMM_02` / `IMM_03`. The instance reads `SiteId` and `MachineId` from them. They come from [seedSites/](seedSites/) (see [Seeding](#seeding)); on a node seeded before that, set them in the UI or run `docker compose --profile init run --rm initCentralHub` and restart the node.
4. On each site Hub, import its `multisite_site_*.json`. The import needs `IMM_Status` to be on the site already (step 2).
5. On each site, test-read the instance `IMM_Status`: the same attributes come out of three different sources.

Each site file contains the site's lookup map `IMM_Mode` (its own mode codes → `AUTOMATIC` / `MANUAL` / `SETUP` / `OFF`): `1/3/4/5` (EUROMAP 83) at A, PLC codes `1/2/3/0` at B, `Auto/Hand/Changeover/Idle` at C. `Mode` is `return {{LookupMap.IMM_Mode}}[mode].mode;`, the same expression at every site; only the map's keys differ (code `3` is MANUAL at A but SETUP at B). An unknown code makes the expression fail, and the instance attribute's default value `OFF` applies.

**Demo**

1. **One approved model:** show `IMM_Status` in Central and its version history in Git.
2. **Different local mappings:** open each site's instance and its `IMM_Mode` lookup map from Central. Same model; each site has its own source tags, its own mode codes in `IMM_Mode`, its own unit conversion for `CycleTime_s` (milliseconds or tenths of a second) and its own `site` / `machineId` System Variables.
3. **Controlled rollout:** import `multisite_model_v2.json` on Central and run **Project → Compare** with Site A: the only difference is the model. Sync `MultiSite_Model` to Site A, then map the new attribute in Site A's instance, reading the input `avg_cycle_time` (already in the site files): `return {{Connection.site_a_imm.avg_cycle_time}} / 1000;`. Then Site B (same, `site_b_plc`, `/ 1000`) and Site C (`site_c_scada`, `/ 10`).
4. **Rollback of Site B only:** put model v1 back on Site B (import `multisite_model_v1.json` there). Compare again: Site B is on v1, Sites A and C on v2.

After a rollback, the instance keeps its `AverageCycleTime_s` mapping, but the Hub ignores it while the model is v1. Rolling a site back through Sync may not update the model's `modelVersion` label, so use Compare and the attribute list, not the label, to show which version a site runs.

## Stopping / cleaning up

```bash
# from each simulator folder (euromap/, dataqualitydemo/, mesrequestdemo/)
docker compose down

# from the repo root
docker compose down      # keep volumes (app data, configs)
docker compose down -v   # also remove volumes: wipes all node, DB and Caddy state
```

Stop the simulator stacks before running `docker compose down` on the hub stack. Otherwise Docker can't remove `hubdemo_hbnet` while their containers are still attached to it.

## Known issues

- The Highbyte node healthcheck uses `nc`, which isn't installed in the image, so those containers report as unhealthy. `bash -c '</dev/tcp/localhost/45245'` works in that image as a replacement check.
