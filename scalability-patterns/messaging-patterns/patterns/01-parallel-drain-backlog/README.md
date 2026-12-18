# Pattern 1: Drain a burst as fast as possible

This sample supports the [Process messages in parallel](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-01-process-messages-in-parallel#drain-a-spike-fast) article. It holds the full test setup, results, charts, and queries.

## What it shows

How fast a Logic Apps Standard app clears a sudden spike of orders from a Service Bus
queue when nothing caps the trigger. The trigger splits each batch into one run per
message, so the backlog moves into the app's job queue, which is meant to drive
scale-out. Pattern 2b sends the same burst and drains it at a fixed rate instead.

## Flow

```
Locust (Azure Load Testing, BurstShape) --sendMessages--> queue "orders"
  -> orders-drain-fast (stateful)
       trigger: Service Bus receiveQueueMessages (built-in, managed identity), splitOn per message,
                maxMessageBatchSize 100, no runtimeConfiguration.concurrency
       Process_order: calls shared stateless child workflow "process-order"
            Liquid transform -> C# custom code (OrderEnricher) -> Cosmos DB upsert -> Response
```

The parent action `Process_order` sets the tracked properties `messageId`,
`enqueuedTimeUtc`, `sentAtUtc` and `pattern`, which the end-to-end latency query uses.
The child is stateless, so the call is synchronous and has no run history of its own.

## Settings (`params.json`)

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 1, `maximumElasticWorkerCount` 20, prewarmed count not set (platform default), runtime scale monitoring off |
| Queue `orders` | lock 5 min, max delivery 10, 5 GB, no sessions |
| Trigger | `maxMessageBatchSize` 100, `splitOn` on, no concurrency setting |
| host.json | `extensions.serviceBus.maxMessageBatchSize = 100`, `prefetchCount = 0` |
| `hostSettings`, `extraAppSettings` | none |
| Load (same as 2b) | 60 s baseline (1 user, 5 messages/s), 120 s burst (5 users x 50 messages x 1 batch/s = 250 msg/s), 60 s quiet; 1 engine; 10 min drain |

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 01-parallel-drain-backlog
```

The script creates the resource group `rg-msgpat-01-parallel-drain-backlog` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/01-parallel-drain-backlog/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 01-parallel-drain-backlog
.\scripts\Invoke-LoadTest.ps1    -Pattern 01-parallel-drain-backlog            # burst shape from params.json
.\scripts\Export-Results.ps1     -Pattern 01-parallel-drain-backlog -StartUtc <start> -EndUtc <after drain>
.\patterns\01-parallel-drain-backlog\tools\Run-Queries.ps1 -Pattern 01-parallel-drain-backlog -RunId <runId> -StartUtc <start> -EndUtc <after drain>
.\scripts\Set-PatternScale.ps1   -Pattern 01-parallel-drain-backlog -Down
.\patterns\01-parallel-drain-backlog\tools\Reset-Queue.ps1 -Pattern 01-parallel-drain-backlog
```

Before you start the load, confirm that the trigger is taking messages: send a few
messages and check that `Upsert_order` appears in App Insights. A cold or restarted app
can leave the trigger idle for several minutes, which inflates the measured latency.

The drain takes far longer than the 10 min `drainMinutes`. Wait until the last
`Upsert_order` appears in App Insights, then export with an `-EndUtc` after it.
`Run-Queries.ps1` runs the KQL files in `queries/` and writes JSON to
`results/01-parallel-drain-backlog/<runId>/custom`.

## Results

Run `run-20261122-075446` (westus3, WS1), window 07:54Z to 08:48Z:

| Metric | Value |
|---|---|
| Messages sent | 30,500 (load ended 08:05:23Z) |
| Workflow runs completed | 30,500 (0 failed) |
| Drain time | 2,782 s (46.4 min) from first send; 38.6 min after the load ended |
| Average throughput | 10.97 runs/s (peak 23.7/s over 10 s; export peak 16.5/s per minute) |
| Flatness of runs/s | stdev 4.69, CV 0.43, p10 5/s, p90 18/s |
| Cosmos upserts | mean 11.0/s, stdev 5.1, peak 28.1/s |
| Run duration | p50 611 s, p95 1,088 s, p99 1,536 s |
| End-to-end latency (enqueue to run end) | p50 1,523 s, p95 2,517 s, p99 2,591 s |
| Action p50 / p95 | `Process_order` 11.9 s / 29.0 s; `Upsert_order` 1.7 s / 10.1 s |
| Peak `orders` backlog | 24,450 messages |
| Max instances | 1 |
| Failed actions, exceptions, dead letters, skipped triggers | 0 |

![Timeline of the drain-a-spike test: a burst of up to about 15,000 messages a minute builds a backlog of about 25,000; processing holds at about 2,000 to 3,000 a minute on one instance at about 97% CPU until the backlog clears.](media/drain-spike-timeline.png)

Charts: `throughput.png`, `run-latency.png`, `e2e-latency.png`, `queue-backlog.png`,
`instances.png`, `failures.png`. Custom query output: `custom/*.json`.

### Why it did not drain faster

- The app never scaled past one instance, although `maximumElasticWorkerCount` is 20 and
  the job queue held about 20,000 waiting runs. Runtime scale monitoring was off, so the
  platform scaler did not add workers. Raise `minimumElasticInstanceCount` if the drain
  needs more instances; do not rely on scale-out.
- `splitOn` completes each Service Bus message when it creates the run. The queue
  emptied in minutes, but the work then waited in the storage job queue. Queue depth is
  therefore not a measure of progress; count run ends in App Insights instead.
- With 20,000 runs in flight on one instance, every action slowed down: `Process_order`
  p50 was 11.9 s, against 0.65 s in pattern 2b. Contention cancelled most of the gain
  from not capping the trigger. This run drained only about 25% faster than 2b.

## Monitor in Application Insights

Run these queries on the Application Insights **Logs** page, or run them all with
`tools/Run-Queries.ps1`. The script replaces the `{{startUtc}}`, `{{endUtc}}`, and `{{workflowName}}` values at the top of each file.

- [timeline-per-minute.kql](queries/timeline-per-minute.kql): finished runs, Cosmos DB upserts, and instances each minute.
- [runs-per-second-flatness.kql](queries/runs-per-second-flatness.kql): how steady the run rate is.
- [downstream-upserts-per-second.kql](queries/downstream-upserts-per-second.kql): Cosmos DB upserts a second.
- [skipped-triggers.kql](queries/skipped-triggers.kql): skipped triggers and waiting-run limit errors.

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

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 01-parallel-drain-backlog** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-01-parallel-drain-backlog` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 01-parallel-drain-backlog
.\scripts\Deploy-Dashboard.ps1 -Pattern 01-parallel-drain-backlog
```

## Notes

- Removing trigger concurrency from a workflow that has used it makes the workflow stop
  taking messages (`CannotDisableTriggerConcurrency`). Deploy under a new workflow name.
- With concurrency on, `splitOn` accepts at most 100 items per batch; keep
  `maxMessageBatchSize` at 100 or less.
- The export counts only `measurement.workflowName` (the parent). Child action timings
  come from `action-durations.json`.

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 01-parallel-drain-backlog -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-01-parallel-drain-backlog
```
