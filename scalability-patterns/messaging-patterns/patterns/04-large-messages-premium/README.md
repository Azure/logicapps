# Pattern 4: Large messages inline (Service Bus Premium)

## What it shows

How a Logic Apps Standard app handles 1-5 MB order payloads sent directly in the message on a
Service Bus Premium queue with a 10 MB maximum message size. Compare it with
[5a](../04-large-messages-claim-check/README.md), which sends the same payloads through a blob claim check.

For the design, configuration, and failure behavior, see
[Handle large messages in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-04-large-messages).
## Flow

```
Locust (Azure Load Testing) --sendMessages, one 1/2.5/5 MB message--> queue "orders" (Premium, 10 MB max)
  -> orders-premium-large (stateful)
       trigger: Service Bus receiveQueueMessages (built-in, managed identity), splitOn,
                maxMessageBatchSize 10, no trigger concurrency limit
       Process_order: calls child "process-order" with the order header (lines array emptied)
            Liquid transform -> C# custom code (OrderEnricher) -> Cosmos DB upsert -> Response
```

## Settings (`params.json`)

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 2, `maximumElasticWorkerCount` 20 |
| Service Bus | Premium, 1 MU; queue `orders` lock 5 min, max delivery 10, 5 GB, `maxMessageSizeInKilobytes` 10240 |
| Trigger | `maxMessageBatchSize` 10, `splitOn`, no `runtimeConfiguration.concurrency` |
| host.json | `extensions.serviceBus.maxMessageBatchSize = 10`, `prefetchCount = 0` |
| Load | 2 users x 1 engine x 1 message x 1/s = 2 msg/s for 10 min (1,200 messages), 10 min drain |
| Payloads | rotate 1,024 / 2,560 / 5,120 KB (`PAYLOAD_SIZES_KB`) |

The kit Bicep has no setting for the maximum message size, so `setup.ps1` recreates the
`orders` queue with `az servicebus queue create --max-message-size-in-kilobytes 10240`.

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 04-large-messages-premium
```

The script creates the resource group `rg-msgpat-04-large-messages-premium` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Premium namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/04-large-messages-premium/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

After every deployment, run `.\patterns\04-large-messages-premium\setup.ps1`. It raises the queue's maximum message size and empties the queue. The Service Bus Premium namespace bills by the hour, so clean up after the run.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 04-large-messages-premium
.\patterns\04-large-messages-premium\setup.ps1    # raises the queue maximum message size, purges the queue
.\scripts\Invoke-LoadTest.ps1    -Pattern 04-large-messages-premium
.\scripts\Export-Results.ps1     -Pattern 04-large-messages-premium
.\scripts\Set-PatternScale.ps1   -Pattern 04-large-messages-premium -Down
az servicebus namespace delete -g rg-msgpat-04-large-messages-premium -n <namespace>   # Premium bills hourly
```

The Premium namespace for the run was deleted after export. Run `Deploy-Pattern.ps1` and
`setup.ps1` again to recreate it.

## Results

**Workload and goal:** Azure Load Testing (Locust, 2 users) sent 2 messages a second for 10
minutes, 1,200 messages in total, then allowed a 10-minute drain. Payloads rotated through
1,024, 2,560, and 5,120 KB JSON orders. The goal was to process every message with no size or
memory errors and keep up with the send rate. The app ran on WS1: minimum 2 instances, maximum
20, `extensions.serviceBus.maxMessageBatchSize` 10, `splitOn`, no trigger concurrency limit.
The namespace was Service Bus Premium, 1 messaging unit, with the queue maximum message size
raised to 10 MB. Each run called a shared child workflow with the order header only.

These runs were small. The numbers are observations from this test, not limits of the design.

Run `run-20261122-082900`: westus3, WS1, 2 msg/s for 10 min, then a 10 min drain. Export:
`results/04-large-messages-premium/run-20261122-082900/` (`summary.json`, CSVs, `throughput.png`,
`run-latency.png`, `e2e-latency.png`, `queue-backlog.png`, `instances.png`, `failures.png`).

| Metric | Value |
|---|---|
| Messages sent | 1,202 |
| Messages completed by the broker | 313 (860 still active at 08:59) |
| Peak `orders` backlog | 996 |
| Parent runs started / ended | 205 / 155 (all ended runs succeeded) |
| Run duration | p50 8.9 s, p95 842 s |
| End-to-end latency | p50 259 s, p95 1,065 s |
| Child runs ended | 155, p50 3.1 s, p95 23.3 s |
| Instances | 2 throughout |
| Memory working set (max per 5 min) | 0.9-1.7 GB until 08:30, then 2.65-2.72 GB |
| Failures | 0 failed actions, 0 dead letters, no size or memory errors |

The sample did not drain; `drainSeconds` (1,167) is from the first send to the last run end.

Sends, completions, backlog, instance count, CPU, and memory per minute:

![Premium sample sends, completions, backlog, instance count, CPU, and memory per minute](media/5b-timeline.png)

Sends and completions per minute:

![Premium sample sends and completions per minute](media/5b-premium-large-throughput.png)

Latency rose from seconds to minutes as memory filled:

![Premium sample latency rising from seconds to minutes as memory fills](media/5b-premium-large-e2e-latency.png)

### Why

- Runs ended steadily (155 by 08:51) but at well under 2 msg/s, so the backlog grew. Once
  memory reached about 2.7 GB the run duration rose from seconds to minutes.
- No run hit a size limit. The Service Bus built-in trigger has no size check of its own
  (`ServiceBusWorkflowMessage.cs` builds the body without a limit), so the queue's
  `maxMessageSizeInKilobytes` is the only limit.
- Compared with 5a, 5b ended more than twice as many runs with lower latency, because there is
  no second read of the payload. Both reached the same memory plateau.

## Monitor in Application Insights

In Application Insights, on the **Logs** page, replace the `let` values before you run these
queries. The same queries are in [`queries/`](queries/):
[runs-by-workflow.kql](queries/runs-by-workflow.kql),
[actions-by-workflow.kql](queries/actions-by-workflow.kql),
[host-restarts.kql](queries/host-restarts.kql), and
[size-memory-errors.kql](queries/size-memory-errors.kql).

Run starts and ends per workflow and status:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
traces
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Runs'
| extend ev = tostring(customDimensions.EventName), wf = tostring(parse_json(tostring(customDimensions.resource)).workflowName), status = tostring(parse_json(tostring(customDimensions.prop__properties)).status), durationMs = todouble(customDimensions.prop__durationInMilliseconds)
| summarize n = count(), p50 = percentile(durationMs, 50), p95 = percentile(durationMs, 95), firstAt = min(timestamp), lastAt = max(timestamp) by ev, wf, status
```

Errors that mention size or memory limits:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
union exceptions, traces
| where timestamp between (startTime .. endTime)
| where severityLevel >= 3 or itemType == 'exception'
| extend text = strcat(tostring(type), ' ', tostring(outerMessage), ' ', message)
| summarize n = count(), sample = take_any(substring(text, 0, 200)) by sizeOrMemory = text has_any ('SizeExceeded', 'OutOfMemory', 'too large', 'MessageSizeExceeded', 'QuotaExceeded'), itemType
```

Also chart **Metrics** > **Memory working set**. Memory can reach a plateau and slow runs with
no error reported.

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 04-large-messages-premium** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-04-large-messages-premium` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 04-large-messages-premium
.\scripts\Deploy-Dashboard.ps1 -Pattern 04-large-messages-premium
```

## Notes

- The `results` queue keeps the default Premium 1,024 KB limit.
- Smoke run `run-20261122-080948`: 129 runs succeeded, run p50 6.7 s, p95 12.0 s, end-to-end
  p50 226 s, p95 427 s. One run failed on `createArray()` before the fix to `json('[]')`.
- Cost: Premium 1 MU is about $0.93 an hour (about $677 a month), whatever the load.
- Queries: `queries/runs-by-workflow.kql`, `queries/actions-by-workflow.kql`,
  `queries/host-restarts.kql`, `queries/size-memory-errors.kql`, plus the kit queries in
  `scripts/queries/`.

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 04-large-messages-premium -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-04-large-messages-premium
```

Scaling down doesn't stop Service Bus Premium billing. Delete the namespace or the resource group when the run ends.
