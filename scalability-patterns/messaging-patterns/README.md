# Logic Apps Standard + Service Bus benchmark kit

This kit deploys a Logic Apps Standard app, a Service Bus namespace, Cosmos DB, App Insights
and Azure Load Testing into one resource group per pattern. It drives load with Locust, then
exports results and charts. The shared code stays the same for every pattern. Each pattern is
defined only by the files in `patterns/<id>/`.

## Pattern index

| Pattern | Folders |
|---|---|
| 1 Process messages in parallel | `01-parallel-max-throughput`, `01-parallel-drain-backlog`, `01-parallel-child-workflow-type` |
| 2 Batch trigger | `02-batch-steady-drain`, `02-batch-sustained-rate`, `02-batch-deadline`, `02-batch-window`, `02-batch-trickle`, `02-batch-fixed-rate`, `02-batch-vs-concurrency` |
| 3 Limit concurrent runs | `03-limit-concurrent-runs` |
| 4 Large messages | `04-large-messages-claim-check`, `04-large-messages-premium` |
| 5 Strict order | `05-strict-order-sessions` |
| 6 Peek-lock and long-running work | `06-peek-lock-long-running` |

## Layout

| Path | Contents |
|---|---|
| `infra/main.bicep`, `infra/modules/` | Plan + Logic App (user-assigned identity), Service Bus (queues, topics, subscriptions, `results` queue), Log Analytics + App Insights, Cosmos DB serverless (`msgpat`/`items`, `/pk`), storage, identity and role assignments, Azure Load Testing. |
| `shared/logicapp/` | Base app: `host.json`, `connections.json` (Service Bus + Cosmos with managed identity), child workflow `process-order`, `Artifacts/Maps/order.liquid`, custom code output in `lib/custom/` (built on first deploy). |
| `shared/customcode/` | Source for the net8 custom code function `OrderEnricher`. |
| `patterns/<id>/` | One folder per pattern: `params.json`, `workflows/`, `loadtest/`, `README.md`, optional `host.json`, `connections.json` and `Artifacts/`. |
| `scripts/` | Deploy, load test, export, scale and chart scripts; `queries/*.kql` (see `scripts/queries/README.md`). |
| `results/<id>/` | `deployment.json`, `last-run.json` and one folder per run with CSV, JSON and PNG output. |

## Prerequisites

- PowerShell 7, Azure CLI with the `load`, `logicapp` and `application-insights` extensions, Bicep.
- `az login` to the target subscription. You need rights to create resource groups and role assignments.
- Python 3 for charts and local sends. The scripts use `MSGPAT_PYTHON` if set, then the first
  Python 3 on PATH. Don't use the Python that ships with Azure CLI: it ignores `PYTHONPATH`, so it
  can't load the kit packages. Install packages into the kit once:
  `python -m pip install --upgrade --target .tools\pylib matplotlib numpy azure-servicebus azure-identity azure-storage-blob azure-cosmos`
- .NET 8 SDK. `Deploy-Pattern.ps1` builds the custom code on first use with `dotnet build shared\customcode\OrderEnricher -c Release`,
  which copies the assemblies into `shared/logicapp/lib/custom/`.

Each pattern README has Deploy, Run, Dashboard and Clean up sections. `Deploy-Pattern.ps1`
creates the resource group `rg-msgpat-<pattern>` and writes the resource names to
`results/<pattern>/deployment.json`, which the other scripts read. Git ignores that file.

## Dashboard

`Deploy-Pattern.ps1` also deploys an Application Insights workbook for the pattern, built from
the pattern's `queries/*.kql` (or `scripts/queries`). To rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1    -Pattern <pattern>
.\scripts\Deploy-Dashboard.ps1 -Pattern <pattern>
```

## Run loop

```powershell
.\scripts\Deploy-Pattern.ps1   -Pattern <id> [-Location westus3] [-SkipInfra] [-SkipCode] [-SkipWhatIf]
.\scripts\Invoke-LoadTest.ps1  -Pattern <id> [-DurationMinutes n] [-Users n] [-EngineInstances n] [-BatchSize n] [-BatchesPerUserPerSecond n] [-DrainMinutes n] [-NoWait]
.\scripts\Export-Results.ps1   -Pattern <id> [-RunId run-...] [-StartUtc ... -EndUtc ...] [-SkipCharts]
python .\scripts\New-Charts.py results\<id>\<runId>       # Export-Results already runs this
.\scripts\Set-PatternScale.ps1 -Pattern <id> -Down        # or -Up; never deletes the resource group
```

1. **Deploy** builds `infra/main.bicep` and runs what-if, then deploys into `rg-msgpat-<id>`.
   If the region has no capacity, it retries in `fallbackLocation`. It builds the app from
   `shared/logicapp` plus the pattern's workflows and artifacts, merges `host.json` and
   `connections.json`, and zip deploys. It writes `results/<id>/deployment.json`.
2. **Invoke-LoadTest** copies `patterns/<id>/loadtest/` to `.staging/`, fills the tokens, and
   creates or updates the Azure Load Testing test `msgpat-<id>`. It starts a run, waits for it
   to finish, then waits `drainMinutes`. It writes `results/<id>/last-run.json`.
3. **Export-Results** runs every query in `scripts/queries/` for the run window (start to load
   end + drain, plus 3 minutes for ingestion). It reads Service Bus metrics, then writes CSV,
   JSON, `summary.json` and charts to `results/<id>/<runId>/`.
4. **Set-PatternScale -Down** sets minimum instances and maximum burst to 1 and stops the app.
   `-Up` restores the values from `params.json`.

Charts: `throughput.png` (runs/min), `run-latency.png` and `e2e-latency.png` (p50/p95/p99),
`queue-backlog.png` (Service Bus active/incoming/completed), `instances.png`, `failures.png`.

## Measurement

The kit measures through App Insights telemetry v2, not the `results` queue. The queue exists
for patterns that need a reply channel. Each run's end event gives run duration and status.
The entry workflow's processing action must set these tracked properties:

```json
"trackedProperties": {
  "messageId": "@{triggerBody()?['messageId']}",
  "enqueuedTimeUtc": "@{triggerBody()?['enqueuedTimeUtc']}",
  "sentAtUtc": "@{triggerBody()?['contentData']?['sentAtUtc']}",
  "pattern": "<id>"
}
```

The Locust script stamps `sentAtUtc` in each message, so end-to-end latency is from send to the
end of that action.

## Adding a pattern (contract)

Create `patterns/<id>/` (`<id>` is lowercase, digits and hyphens, e.g. `2b-sessions`). Do not
edit `infra/`, `shared/` or `scripts/`.

| File | Required | Purpose |
|---|---|---|
| `params.json` | yes | Infra and run settings (schema below). |
| `workflows/<name>/workflow.json` | yes | One folder per workflow. Call the child with `"type": "Workflow"`, `"host": {"workflow": {"id": "process-order"}}`, body `{messageId, pattern, order}`. |
| `loadtest/loadtest.yaml` | yes | Copy from 1a; keep the `__TOKEN__` placeholders. |
| `loadtest/locustfile.py`, `locust.conf`, `requirements.txt` | yes | Copy from 1a. The locustfile reads `SB_QUEUE` or `SB_TOPIC`, `SESSION_COUNT`, `BATCH_SIZE`, `BATCHES_PER_USER_PER_SECOND`. Change it only for a new send shape. |
| `README.md` | yes | What it shows, flow, settings, how to run, results. |
| `host.json` | no | Deep-merged over `shared/logicapp/host.json`. |
| `connections.json` | no | Deep-merged over the shared connections (for example, an extra connection). |
| `Artifacts/` | no | Extra maps or schemas, copied into the app. |

Rules:

- Use the built-in Service Bus operations (`receiveQueueMessages`, `receiveTopicMessages`,
  `peekLockQueueMessages`, `sendMessage`, `sendMessages`, `completeMessage`, ...) with connection
  `serviceBus`. Do not mix them with the V2 managed or other Service Bus connector in one app.
- Set tracked properties as above, not `clientTrackingId` from the trigger body on `splitOn`.
- If the pattern has more than one workflow, set `measurement.workflowName` to the entry workflow.

### `params.json` schema

```jsonc
{
  "location": "westus3",                 // primary region
  "fallbackLocation": "swedencentral",   // used on capacity or quota failure
  "planSku": "WS1",                      // WS1 | WS2 | WS3
  "maximumElasticWorkerCount": 20,       // max burst
  "minimumElasticInstanceCount": 1,
  "functionsRuntimeScaleMonitoringEnabled": false, // true only when storage is VNET-restricted
  "serviceBusSku": "Standard",           // Standard | Premium
  "serviceBusPremiumCapacity": 1,        // Premium only
  "queues": [{ "name": "orders", "lockDuration": "PT1M", "maxDeliveryCount": 10,
               "maxSizeInMegabytes": 5120, "requiresSession": false,
               "deadLetteringOnMessageExpiration": false, "enablePartitioning": false }],
  "topics": [{ "name": "events", "maxSizeInMegabytes": 5120,
               "subscriptions": [{ "name": "all", "requiresSession": false, "lockDuration": "PT1M",
                                   "maxDeliveryCount": 10, "sqlFilter": "region = 'west'" }] }],
  "extraAppSettings": { "MY_SETTING": "value" },
  "hostSettings": { "Runtime.Trigger.MaximumWaitingRuns": "200" },   // into extensions.workflow.Settings
  "loadTest": { "queueName": "orders",   // for a topic, omit queueName and set env.SB_TOPIC
                "engineInstances": 1, "users": 20, "spawnRate": 20, "batchSize": 10,
                "batchesPerUserPerSecond": 1, "durationMinutes": 10,
                "env": { "SESSION_COUNT": "0" } },   // extra Locust env vars: SB_TOPIC, SESSION_COUNT, ...
  "drainMinutes": 10,
  "measurement": { "workflowName": "<entry workflow>" }
}
```

Target rate = `users x engineInstances x batchSize x batchesPerUserPerSecond` messages per second.
A `results` queue is always created. App settings always include `serviceBus_fullyQualifiedNamespace`,
`cosmos_endpoint`, `UAMI_RESOURCE_ID` and `UAMI_CLIENT_ID`.

## Verified runtime facts

- `FUNCTIONS_WORKER_RUNTIME=dotnet` and `LOGIC_APPS_CUSTOMCODE_DOTNETVERSION=net8` for net8 custom code.
  Layout: `lib/custom/net8/*.dll` plus `lib/custom/<FunctionName>/function.json`.
- Custom code `ILogger` output lands in `traces` with category `Function.<FunctionName>.User`.
- Trigger `splitOn` with run concurrency is allowed. The concurrency limit is 100 runs, and with
  concurrency on, one trigger batch may split into at most 100 runs.
- The built-in Service Bus trigger (`receiveQueueMessages`) completes messages itself. Its batch
  size comes from the trigger input `maxMessageBatchSize`, then host.json
  `extensions.serviceBus.maxMessageBatchSize`, then the default 20. A backlog can return up to
  1000 messages, so set `maxMessageBatchSize` to 100 or less when you use `splitOn` with concurrency.

## Test setup

The pattern docs report results from these runs. Results depend on message size, workflow
design, plan, region, and downstream systems, so treat them as examples, not service limits.

- **Load**: Azure Load Testing ran each pattern's Locust script. It sent about 1 KB JSON orders
  in batches, at a fixed rate or in a burst, for 3 to 15 minutes, then let the app drain.
- **Latency**: from each message's `sentAtUtc` to the end of the run or child workflow.
  **Drain time**: from the first send to the last run end. **Instances**: distinct
  `cloud_RoleInstance` values that sent telemetry.
- **Sample runs**: WS1 plan, 1 to 2 minimum instances, 20 maximum. Service Bus Standard, or
  Premium with 1 messaging unit for large messages. `prefetchCount` 0. Cosmos DB downstream.
  Settings differ per sample, so these runs show how each design behaves but don't rank them.
- **Large-scale runs** (pattern 1a): WS3 plan, 10 always-ready instances, 100 maximum, runtime
  scale monitoring on, 4 or 6 storage accounts. Service Bus Premium with 4 messaging units.
  Cosmos DB autoscale up to 80,000 RU/s. 16 senders in West US 3. Service Bus CPU peaked at
  18% and Cosmos DB returned no 429 responses.
- **Charts**: each timeline has Load and processing, Scale-out, and Resources panels. Memory
  sits near 50% even when idle, so watch its changes, not its level. In workflow diagrams, red
  dashed arrows show steps that run after a failure or timeout.

Other findings from the runs:

- A Standard tier namespace throttled at about 1,070 messages a second.
- Changing an app setting restarts the host, which pauses processing.
- `createArray()` with no arguments fails. Use `json('[]')`.
- Stateless workflows don't support Wait, and a stateless For each failed with more than 100 items.
- With Cosmos DB capped at 30,000 RU/s, about 581,000 messages weren't processed. The trigger had
  already completed them, so size the downstream store for peak load.

## Known issues

- Azure Load Testing spends about 3.5 minutes provisioning before it sends load.
- In `loadtest.yaml`, list `locust.conf` only as `properties.userPropertyFile`. Listing it also in
  `configurationFiles` fails with `InvalidFileName`.
- `pip install --target` into an existing folder needs `--upgrade`.
- `ScaleControllerLogs` "Failed to initialize scale monitoring" exceptions are harmless.
- The plan scales on the Logic Apps job queue, not on the Service Bus backlog. Trigger
  concurrency and `maximumWaitingRuns` cap how much work reaches the job queue, so a capped
  trigger can stay on one instance while the backlog grows. See pattern 1a's results.
- App Insights data arrives 2 to 5 minutes late; export after the drain.
- A trigger batch larger than the `splitOn` limit fails the trigger. The trigger abandons the
  messages, and after `maxDeliveryCount` they go to the dead-letter queue. The reason appears
  only in the Kudu host log (`LogFiles/Application/Functions/Host`), not in App Insights.
- `clientTrackingId` from the trigger body combined with `splitOn` fails the same way. Use tracked properties.
- Stateless child workflows keep no run history. Their run events still reach App Insights, so
  filter run queries by workflow name or counts double.
- A Standard Service Bus send batch is limited to 256 KB. `Send-TestMessages.py` splits batches
  that exceed it; keep Locust batches under the limit.
- `az monitor app-insights query --analytics-query` mishandles multi-line KQL. The scripts post
  the `.kql` files through `az rest`, which keeps line breaks; for ad hoc runs, use the portal or
  put the query on one line.
