# Pattern 1: Maximum throughput, steady high load

This sample supports the [Process messages in parallel](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-01-process-messages-in-parallel) article. It holds the full test setup, results, charts, and queries.

## What it shows

How many orders a Logic Apps Standard app can take from a Service Bus queue each second
under a constant, high send rate. It also shows how the elastic plan scales out and
whether the queue backlog stays flat or grows.

## Flow

```
Locust (Azure Load Testing) --sendMessages, batches of 10--> queue "orders"
  -> orders-max-throughput-v2 (stateful)
       trigger: Service Bus receiveQueueMessages (built-in, managed identity), splitOn per message,
                maxMessageBatchSize 100, no trigger concurrency limit
       Process_order: calls shared child workflow "process-order"
            Liquid transform -> C# custom code (OrderEnricher) -> Cosmos DB upsert -> Response
```

The trigger auto-completes messages. The parent action `Process_order` sets the tracked
properties `messageId`, `enqueuedTimeUtc`, `sentAtUtc` and `pattern`, which the end-to-end
latency query uses.

The workflow is named `orders-max-throughput-v2` because the runtime does not let you remove a
trigger concurrency setting from an existing workflow (`CannotDisableTriggerConcurrency`). The
old workflow stopped taking messages after the change. A new workflow name avoids this.

## Settings (`params.json`)

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 2, `maximumElasticWorkerCount` 20 |
| Queue `orders` | lock 5 min, max delivery 10, 5 GB, no sessions |
| Trigger | `maxMessageBatchSize` 100, `splitOn`, no `runtimeConfiguration.concurrency` |
| host.json | `extensions.serviceBus.maxMessageBatchSize = 100`, `prefetchCount = 0` |
| Load | 20 users x 1 engine x 10 messages x 1 batch/s = 200 msg/s for 10 min, 10 min drain |

Changes from the pilot: the trigger concurrency limit (100 runs, `maximumWaitingRuns` 100) is
gone, and the plan keeps at least 2 instances instead of 1.
## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 01-parallel-max-throughput
```

The script creates the resource group `rg-msgpat-01-parallel-max-throughput` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/01-parallel-max-throughput/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 01-parallel-max-throughput
.\scripts\Invoke-LoadTest.ps1    -Pattern 01-parallel-max-throughput            # defaults from params.json
.\scripts\Export-Results.ps1     -Pattern 01-parallel-max-throughput            # KQL + metrics + charts
.\scripts\Set-PatternScale.ps1   -Pattern 01-parallel-max-throughput -Down
```

For a short check, run
`.\scripts\Invoke-LoadTest.ps1 -Pattern 01-parallel-max-throughput -DurationMinutes 5 -Users 5 -DrainMinutes 4`
(50 msg/s).

Between runs, reset the queue with
`.\patterns\02-batch-window\tools\Reset-Queue.ps1 -Pattern 01-parallel-max-throughput` and wait
for the earlier runs to finish. The trigger completes each message when it starts a run, so an
empty queue does not mean the app is idle. Before the next run, check that finished
`Process_order` requests a minute in Application Insights have dropped to near zero. In one
validation run this took about 30 minutes after the queue reset.

A deployment or app-setting change restarts the host. In one validation run, only one of the
two always-ready instances processed work after such a restart, which cut throughput by
about a third. Restart the app with `az webapp restart` and check that two
`cloud_RoleInstance` values send telemetry before you start the load.

## Results

See `results/01-parallel-max-throughput/<runId>/summary.json` and the PNG charts beside it
(`throughput.png`, `run-latency.png`, `e2e-latency.png`, `queue-backlog.png`, `instances.png`,
`failures.png`).

### Large-scale runs

These runs show how far one app scales. They used a larger setup than `params.json`:

| Setting | Value |
|---|---|
| Plan | WS3, 10 always-ready instances, maximum 100, runtime scale monitoring on |
| Storage | 4 accounts (`Runtime.ScaleUnitsCount` 4) |
| Service Bus | Premium, 4 messaging units, lock 1 min |
| Cosmos DB | autoscale up to 80,000 RU/s, indexing only the queried paths |
| Trigger | batch 100 with `splitOn`, child workflow `process-order` |
| Load | about 1 KB JSON orders from 16 processes: 200 msg/s warm-up, 2,000 msg/s for 15 min, then 3,000 and 4,000 msg/s |

| Send rate | Result |
|---|---|
| 200 msg/s | Held; p95 0.3 s end to end |
| 2,000 msg/s | Held on 50-60 instances; p50 0.3 s, p95 5.4 s, p99 16.2 s (last 10 min) |
| 3,000 msg/s | About 2,550 msg/s processed; p95 311 s |
| 4,000 msg/s | About 2,200 msg/s and falling |

- Storage set the limit. The main storage account reached about 40,000 transactions a second
  and throttled; the scale-unit accounts did not. Each message cost about 18 storage
  transactions.
- Service Bus CPU peaked at 18%. Cosmos DB returned no 429 errors.
- 88 of 6.06 million messages were lost and about 1.7% ran twice. An earlier run with Cosmos
  capped at 30,000 RU/s lost about 581,000 messages: the trigger had already completed them on
  the queue when the child failed.
- Above 3,000 msg/s the queue stayed empty while the backlog grew inside the app. Track finished
  runs, not queue depth.

![App scales from 10 to about 83 instances. Above 3,000 msg/s a backlog of about 1.16 million messages builds up and then drains in about 14 minutes.](media/large-scale-design-a-timeline.png)

The app ran on about 80 instances and drained the backlog of about 1.16 million messages in about
14 minutes.

#### Two trigger workflows

`workflows/orders-max-throughput-v2-b` is an exact copy of `orders-max-throughput-v2` under a
different name. Both read the same queue and call the same child workflow. `excludeWorkflows`
in `params.json` leaves the copy out of the deployment, so the default run uses one trigger. To
run two triggers, remove `orders-max-throughput-v2-b` from `excludeWorkflows` and redeploy with
`-SkipInfra`. The `FlowState` app setting does not stop a built-in Service Bus trigger, so use
`excludeWorkflows` rather than disabling the workflow. The same
environment then ran 200 msg/s warm-up, 2,000 msg/s for 15 minutes and 3,000 msg/s for
10 minutes.

| Send rate | One trigger | Two triggers |
|---|---|---|
| 2,000 msg/s (last 10 min) | p50 0.3 s, p95 5.4 s, p99 16.2 s | p50 0.2 s, p95 0.5 s, p99 1.0 s |
| 3,000 msg/s | About 2,550 msg/s processed, p95 311 s | Held; about 3,000 msg/s processed; p50 0.3 s, p95 2.3 s, p99 5.0 s (last 8 min) |
| Instances | 50-60, then 75-81 | 70-79 |
| Lost messages | 88 (whole run, including 4,000 msg/s) | 0 of 3.66 million |
| Failed trigger runs, whole run | 447,169, mostly at 3,000 and 4,000 msg/s | 0 |

- Latency comes from a 10% sample of Cosmos DB documents. Every message has a matching Cosmos DB
  document.
- The one-trigger run also sent 4,000 msg/s; the two-trigger run did not.
- About 300-350 messages waited in the queue on average at each rate. The queue drained to 0
  and nothing was dead-lettered.
- At 3,000 msg/s the main storage account throttled under 1% of requests. The run did not try
  higher rates. To go further, split the triggers across apps, each with its own storage.
- Each copy must process messages idempotently, because either copy can receive any message.

### Small sample runs

These runs used `params.json`: westus3, WS1, 200 msg/s target for 10 min, then a 10 min drain.
They had no runtime scale monitoring, so the app stayed at its minimum instance count. Don't
read them as capacity.

| Metric | Pilot `run-20261122-070617` | Tuned `run-20261122-081110` |
|---|---|---|
| Trigger concurrency | 100 runs, 100 waiting | none |
| Minimum instances | 1 | 2 |
| Messages sent | 120,120 | 120,200 |
| Parent runs completed in the window | 3,830 | about 25,000 (08:14-08:37) |
| Completed runs per second | 2.89 average, 3.33 peak | 17-20 steady, 20.1 peak |
| Run duration | p50 1.0 s, p95 2.1 s | p50 241 s, p95 699 s, p99 936 s |
| End-to-end latency | p50 656 s, p95 1,267 s | p50 683 s, p95 1,403 s |
| Peak `orders` backlog | 118,390 | 75,043 |
| Max instances | 1 | 2 (the minimum; no scale-out) |
| Failures | 0 | 4 Cosmos `RequestTimeout` in the child, 0 dead letters |

The summary's 9.25 runs/s average divides by the whole export window, which includes idle
time. Per-minute counts from App Insights show 1,000-1,200 completed runs a minute (17-20/s)
from 08:14 to 08:37 on 2 instances. This is the sustained ceiling for WS1 x 2 with a child call
per message: 200 msg/s is not reachable with this configuration.

### What changed and what did not

- Removing the concurrency limit let the trigger start runs at 25-50 per second, so the app
  took messages off the queue 6-7 times faster than the pilot. The backlog peaked at 75K
  instead of 118K.
- Runs started faster than they finished (starts 1,500-3,000 a minute, ends 700-1,200). The
  extra runs waited inside the app, so run duration rose from 1 s to minutes. Run duration
  here measures waiting, not work.
- The app never added a third instance. Without runtime scale monitoring it doesn't scale on
  Service Bus backlog. The large-scale runs turned it on and set a maximum instance count, and
  scaled to 50-60 instances.
- Each message costs 2 runs (parent and child) and about 5 actions. Moving the child's actions
  into the parent, or using a stateless parent without `splitOn`, removes one run per message.

## Monitor in Application Insights

Run these queries on the Application Insights **Logs** page. Replace the `let` values first, and
set `workflow` to the parent workflow name.

Finished parent runs a minute:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let workflow = '<parent-workflow-name>';
traces
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Runs' and customDimensions.EventName == 'WorkflowRunEnd'
| where tostring(parse_json(tostring(customDimensions.resource)).workflowName) == workflow
| summarize runs = count() by minute = bin(timestamp, 1m)
| order by minute asc
```

The other `splitOn` samples have more queries in their `queries` folders, for example
[timeline-per-minute.kql](../01-parallel-drain-backlog/queries/timeline-per-minute.kql) and
[runs-per-second-flatness.kql](../01-parallel-drain-backlog/queries/runs-per-second-flatness.kql).

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 01-parallel-max-throughput** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-01-parallel-max-throughput` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 01-parallel-max-throughput
.\scripts\Deploy-Dashboard.ps1 -Pattern 01-parallel-max-throughput
```

## Notes

- You cannot remove `runtimeConfiguration.concurrency` from a trigger once a workflow has used
  it. Deploy under a new workflow name, as this sample does.
- Keep `maxMessageBatchSize` at 100 or less. The first smoke run (`run-20261122-061357`) had
  no batch limit: the trigger read 1000 messages from the backlog, failed the `splitOn` limit and
  abandoned them, so only 20 of 15050 messages ran and 600 went to the dead-letter queue.
- Do not set `clientTrackingId` from the trigger body on a `splitOn` trigger. The runtime
  abandons the whole batch with no run history. Use tracked properties instead.
- The child workflow is stateless, so it has no run history; its actions still appear in
  App Insights.

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 01-parallel-max-throughput -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-01-parallel-max-throughput
```
