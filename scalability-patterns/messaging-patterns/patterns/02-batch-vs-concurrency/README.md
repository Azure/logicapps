# Trigger concurrency and batch trigger under heavy load

## What it shows

How two designs behave under heavy load: a Service Bus trigger with trigger concurrency at 100,
and the batch trigger. They serve different scenarios. Trigger concurrency limits how many runs
process messages at once. The batch trigger groups messages for release. This sample reports each
on its own. Both designs run in one Logic Apps Standard app on a WS1 plan (2 to 10 instances) and
get the same load: about 119,000 messages sent at about 500 msg/s for 3 minutes, then a 10-minute
drain. The runs went one after the other, each on its own queue, with the other design's trigger
turned off.

## Flow

### A: trigger concurrency 100

```mermaid
flowchart LR
    L[Locust, 500 msg/s] --> Q[(queue orders-concurrency)]
    Q --> T["orders-concurrency (stateful)<br/>Service Bus trigger, splitOn<br/>concurrency runs 100"]
    T --> P["Process_order<br/>calls process-order"]
    P --> C["process-order (shared)<br/>Liquid -> C# -> Cosmos DB"]
```

### B: batch trigger (1 s, 200)

```mermaid
flowchart LR
    L[Locust, 500 msg/s] --> Q[(queue orders-batch)]
    Q --> I["orders-ingress (stateful)<br/>Service Bus trigger, splitOn<br/>Send to batch"]
    I --> R["orders-receiver<br/>Batch trigger<br/>release every 1 s or at 200 items"]
    R -->|"one call per item"| B["process-batch-item"]
    B --> C["process-order (shared)<br/>Liquid -> C# -> Cosmos DB"]
```

In A, the runtime holds at most 100 runs at once and leaves the rest of the messages on the queue.
In B, the ingress workflow moves messages off the queue into the batch store, and each release
starts one `process-batch-item` run per item. Nothing caps how many of those runs exist at once.

## Settings (`params.json`, `host.json`)

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 2, `maximumElasticWorkerCount` 10 |
| Queues | `orders-concurrency`, `orders-batch`: lock 5 min, max delivery 10, 5 GB |
| host.json | `serviceBus.maxMessageBatchSize` 100, `prefetchCount` 0 |
| A trigger | `runtimeConfiguration.concurrency.runs` 100 (`Runtime.Trigger.MaximumRunConcurrency` default) |
| B release | `releaseCriteria`: `messageCount` 200, `recurrence` every 1 second |
| B host settings | `Runtime.BatchConfiguration.MinimumRecurrenceInterval` 00:00:01, release job every 100 ms, push job every 1 s, `DisableSafetyLimitsRelease` true |
| Load | 50 users x 10 messages x 1 batch/s = 500 msg/s for 3 min, 10 min drain |

The batch trigger accepted these release criteria: `messageCount`, `batchSize` (bytes) and
`recurrence` (`frequency`, `interval`, `startTime`, `timeZone`, `schedule`, `messageCountLimit`).
`messageCountLimit` cannot be combined with `messageCount` or `batchSize`. `recurrence.count`
is rejected.

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 02-batch-vs-concurrency
```

The script creates the resource group `rg-msgpat-02-batch-vs-concurrency` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 10 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders-concurrency`, `orders-batch`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/02-batch-vs-concurrency/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

## Run

```powershell
$p = "02-batch-vs-concurrency"
.\scripts\Deploy-Pattern.ps1 -Pattern $p

# 1. Pick a design: in params.json set loadTest.queueName and measurement.workflowName
#    (A: orders-concurrency / orders-concurrency, B: orders-batch / process-batch-item).
# 2. Turn off the other design's trigger, for example for run B:
az webapp config appsettings set -g rg-msgpat-02-batch-vs-concurrency -n <app> `
    --settings Workflows.orders-concurrency.FlowState=Disabled
# 3. Empty the queues, then load and export.
.\patterns\02-batch-vs-concurrency\tools\Reset-Queue.ps1 -Pattern 02-batch-vs-concurrency
.\scripts\Invoke-LoadTest.ps1    -Pattern $p
.\scripts\Export-Results.ps1     -Pattern $p
.\scripts\Export-PlanMetrics.ps1 -RunFolder results\$p\<runId> -ResourceGroup rg-msgpat-$p
.\patterns\02-batch-vs-concurrency\tools\Run-Queries.ps1 -Pattern $p -RunId <runId> `
    -StartUtc <start> -EndUtc <end>

# 4. Scale down when you're done.
.\scripts\Set-PatternScale.ps1 -Pattern $p -Down
```

`Reset-Queue.ps1` deletes and recreates every queue in `params.json`. Run it before each run,
because a backlog that does not drain carries into the next one.

Changing an app setting restarts the host. Before you start the load, send a few messages and
check that the chosen design starts runs. In one test the host took 26 minutes to start again, and
messages waited on the queue the whole time.

## Results

The two designs serve different scenarios, so the results below stand on their own. They are not
a ranking. Both runs used westus3, WS1 (2 to 10 instances) and the same load.

Kit charts sit beside each run's timeline (`throughput.png`, `run-latency.png`,
`e2e-latency.png`, `queue-backlog.png`, `instances.png`).

### A: trigger concurrency 100

Run `run-20261125-231420`.
[Timeline](../../results/02-batch-vs-concurrency/run-20261125-231420/timeline.png)
(Service Bus in and out, backlog, instances, CPU and memory).

| Metric | Value |
|---|---|
| Messages sent | 119,100 |
| Taken off the queue | about 6 msg/s |
| Orders processed (`Process_order` ended) | 6,002 in about 17 min |
| Processing rate | 5.7-5.9 msg/s average, 6.85 peak, flat with dips to 3/s about every 3 min |
| Runs in flight | p50 28, p95 40, max 49 |
| Run duration | p50 0.73 s, p95 1.28 s |
| End-to-end latency (sent to processed) | p50 506 s, p95 984 s |
| Peak backlog | 117,489 (queue) |
| Instances | 2 (the minimum) |
| CPU, memory | CPU 17-28% average, 87% max; memory 51-54% average |
| Failures | 0 |

- **The rate is steady and bounded.** With 100 runs allowed, only about 30-50 were ever in flight.
  The child call, not the limit, set the pace, and CPU stayed low.
- **The backlog waits on the queue,** where it costs nothing. The backlog did not drain in the
  window, and the scaler did not add instances.
- Use trigger concurrency to limit the rate into a downstream system or to keep the app steady
  under a spike.

### B: batch trigger (release every 1 s or at 200 items)

Run `run-20261125-234025`.
[Timeline](../../results/02-batch-vs-concurrency/run-20261125-234025/timeline.png).

![Heavy-load timeline: incoming messages, processing rate and runs in flight](media/heavy-load-timeline.png)

![Queue backlog during the heavy-load test](media/heavy-load-backlog.png)

| Metric | Value |
|---|---|
| Messages sent | 119,180 |
| Taken off the queue | about 20-65 msg/s (into the batch store) |
| Orders processed (`Process_order` ended) | about 2,077 in 23 min |
| Processing rate | about 1.5 msg/s average, bursts up to 12/s (30 s average), nothing for the first 10 min |
| Batch releases | 42 |
| Runs in flight | p50 809, max about 1,178 |
| `process-batch-item` run duration | p50 235 s, p95 253 s |
| End-to-end latency (sent to processed) | p50 899 s, p95 1,021 s |
| Peak backlog | 119,180 (queue), then moved into the batch store |
| Instances | 1 reported telemetry |
| CPU, memory | CPU about 48% average, 97-99% max; memory 53-56% average, 67% max |
| Failures | 0 |

- **The batch trigger groups messages; it does not throttle them.** Each release starts one child
  run per item with no cap, so more than 1,000 runs piled up on one instance, CPU reached 99%, and
  each run waited about 4 minutes for a worker.
- **Each message costs more work:** an ingress run, a batch store write, a release and a child
  run, on top of the work itself.
- Use the batch trigger when the goal is grouping: one call per group, a time window, or a
  partition. If you must handle items one by one after a release, cap the fan-out, for example
  with a `For each` concurrency limit, instead of calling a workflow per item.
## Notes

- App Insights has no telemetry for B from 23:40 to 23:50. The app restarted after the
  `FlowState` app setting change. The B numbers start at about 23:50.
- In B, the kit summary counts `process-batch-item` runs, so its run duration is the child
  wait time, not the order processing time.
- Service Bus completed-message counts measure intake. In B they show messages moved into the
  batch store, not orders processed. The processing rate comes from `Process_order` action
  ends in the shared child.
- The `completions-per-second` query omits seconds with no completions.

- `Reset-Queue.ps1` dropped about 71,000 messages still queued after run B.
- The app is scaled down (plan WS1, max burst 1, app stopped). The resource group stays.

## Monitor in Application Insights

Replace the `let` values before you run these queries in **Application Insights** > **Logs**.

Release rate: releases every 10 seconds, from the receiver's call to the batch-item workflow. Set `releaseAction` to the name of that action.

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let releaseAction = 'Process_batch';
requests
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Actions'
| extend resource = parse_json(tostring(customDimensions.resource))
| where tostring(resource.actionName) == releaseAction
| summarize releases = count(), failed = countif(success == false) by receiver = tostring(resource.workflowName), bin(timestamp, 10s)
| order by timestamp asc
```

Processing: time to finish a backlog, with send-to-done latency. The producer must stamp `messageId` and `sentAtUtc`, and the workflow must carry them as tracked properties.

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let workflow = '<workflow-name>';
requests
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Actions'
| extend tp = parse_json(tostring(customDimensions.trackedProperties))
| where isnotempty(tp.sentAtUtc)
| where tostring(parse_json(tostring(customDimensions.resource)).workflowName) == workflow
| extend messageId = tostring(tp.messageId), sentAt = todatetime(tp.sentAtUtc)
| extend finishedAt = timestamp + totimespan(duration * 10000)
| summarize finishedAt = max(finishedAt), sentAt = min(sentAt) by messageId
| extend e2eMs = datetime_diff('millisecond', finishedAt, sentAt)
| summarize messages = count(), firstSent = min(sentAt), lastFinished = max(finishedAt),
    e2eP50 = percentile(e2eMs, 50), e2eP95 = percentile(e2eMs, 95), e2eMax = max(e2eMs)
| extend completionMinutes = round(datetime_diff('second', lastFinished, firstSent) / 60.0, 2)
```

This sample's queries are in the [queries](queries) folder:

- [batch-releases-per-second.kql](queries/batch-releases-per-second.kql)
- [completions-per-second.kql](queries/completions-per-second.kql)
- [concurrency-per-second.kql](queries/concurrency-per-second.kql)
- [concurrency-summary.kql](queries/concurrency-summary.kql)
- [e2e-latency.kql](queries/e2e-latency.kql)
- [run-duration.kql](queries/run-duration.kql)
- [timeline-per-minute.kql](queries/timeline-per-minute.kql)

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 02-batch-vs-concurrency** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-02-batch-vs-concurrency` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 02-batch-vs-concurrency
.\scripts\Deploy-Dashboard.ps1 -Pattern 02-batch-vs-concurrency
```

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 02-batch-vs-concurrency -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-02-batch-vs-concurrency
```

## Related documentation

For the design, required settings, and a summary of these results, see [Pace message releases with the batch trigger](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-02-batch-trigger).
