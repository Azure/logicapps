# Pattern 4: Large messages with a claim check (Service Bus Standard)

## What it shows

How a Logic Apps Standard app handles 1-5 MB order payloads when the sender stores the
payload in Blob Storage and puts only a small reference on a Service Bus Standard queue
(256 KB message limit). Compare it with [5b](../04-large-messages-premium/README.md), which sends the
same payloads inline on Service Bus Premium.

For the design, configuration, and failure behavior, see
[Handle large messages in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-04-large-messages).

## Flow

```
Locust (Azure Load Testing, UAMI)
  1. uploads a 1, 2.5 or 5 MB JSON order to container "claims" (Blob Storage, managed identity)
  2. sends a small message {container, blobName, sentAtUtc, payloadKb} to queue "orders"
  -> orders-claim-check (stateful)
       trigger: Service Bus receiveQueueMessages (built-in, managed identity), splitOn,
                maxMessageBatchSize 10, no trigger concurrency limit
       Read_blob:     built-in AzureBlob readBlob (UAMI) - reads the whole blob into the run
       Process_order: calls child "process-order" with the order header (lines array emptied)
            Liquid transform -> C# custom code (OrderEnricher) -> Cosmos DB upsert -> Response
       Delete_blob:   built-in AzureBlob deleteBlob
```

A lifecycle rule (`delete-stale-claims`, 1 day) removes blobs that a failed run left behind.

## Settings (`params.json`)

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 2, `maximumElasticWorkerCount` 20 |
| Service Bus | Standard; queue `orders` lock 5 min, max delivery 10, 5 GB, 256 KB max message |
| Trigger | `maxMessageBatchSize` 10, `splitOn`, no `runtimeConfiguration.concurrency` |
| host.json | `extensions.serviceBus.maxMessageBatchSize = 10`, `prefetchCount = 0` |
| Storage | the app's storage account, container `claims`, Storage Blob Data Contributor for the UAMI |
| Load | 2 users x 1 engine x 1 message x 1/s = 2 msg/s for 10 min (1,200 messages), 10 min drain |
| Payloads | rotate 1,024 / 2,560 / 5,120 KB (`PAYLOAD_SIZES_KB`) |

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 04-large-messages-claim-check
```

The script creates the resource group `rg-msgpat-04-large-messages-claim-check` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/04-large-messages-claim-check/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

After every deployment, run `.\patterns\04-large-messages-claim-check\setup.ps1`. It sets the `blob_endpoint` app setting, creates the blob container, assigns the blob role to the managed identity, adds the lifecycle rule and empties the queue.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 04-large-messages-claim-check
.\patterns\04-large-messages-claim-check\setup.ps1      # app setting blob_endpoint, container, RBAC, lifecycle rule, queue purge
.\scripts\Invoke-LoadTest.ps1    -Pattern 04-large-messages-claim-check
.\scripts\Export-Results.ps1     -Pattern 04-large-messages-claim-check
.\scripts\Set-PatternScale.ps1   -Pattern 04-large-messages-claim-check -Down
```

Run `setup.ps1` after every deployment. `setup.ps1 -PurgeOnly` only empties the queue. The
UAMI is shared by the app and the Azure Load Testing engine, so one role assignment covers
both the upload and the read.

## Results

**Workload and goal:** Azure Load Testing (Locust, 2 users) sent 2 messages a second for 10
minutes, 1,200 messages in total, then allowed a 10-minute drain. Payloads rotated through
1,024, 2,560, and 5,120 KB JSON orders. The goal was to process every message with no size or
memory errors and keep up with the send rate. The app ran on WS1: minimum 2 instances, maximum
20, `extensions.serviceBus.maxMessageBatchSize` 10, `splitOn`, no trigger concurrency limit.
Each run called a shared child workflow with the order header only. The workflow read the whole
blob, called the child, then deleted the blob. Because the workflow loaded every payload, this
test shows a claim check that keeps the queue small. It doesn't show the memory savings of
passing only the reference.

These runs were small. The numbers are observations from this test, not limits of the design.

Run `run-20261122-082901`: westus3, WS1, 2 msg/s for 10 min, then a 10 min drain. Export:
`results/04-large-messages-claim-check/run-20261122-082901/` (`summary.json`, CSVs, `throughput.png`,
`run-latency.png`, `e2e-latency.png`, `queue-backlog.png`, `instances.png`, `failures.png`).

| Metric | Value |
|---|---|
| Messages sent | 1,200 |
| Messages completed by the broker | 706 (304 still active at the end) |
| Peak `orders` backlog | 752 |
| Parent runs started / ended | 251 / 64 (all ended runs succeeded) |
| Run duration | p50 375 s, p95 1,083 s |
| End-to-end latency | p50 920 s, p95 1,163 s (64 runs) |
| Read_blob | 82 calls, p50 4.9 s, p95 26.6 s |
| Child runs ended | 59, p50 4.2 s, p95 23.8 s |
| Instances | 2, then 1 from 08:40 |
| Memory working set (max per 5 min) | 2.5-2.77 GB from 08:10, on a WS1 (about 3.5 GB) |
| Failures | 0 failed actions, 0 dead letters, no size or memory errors |

The export window starts at 08:12, so it also holds the smoke run. Its `drainSeconds` (1,230)
is from the first send to the last run end, not a true drain time: the sample did not drain.
Custom queries in `queries/` give the per-workflow numbers above.

The queue didn't drain. Only 64 of the 251 parent runs that started finished in the measured
window. Later, runs stopped finishing while the app kept starting new ones.
Messages stayed small, but each run still loaded the whole blob.

Sends, completions, backlog, instance count, CPU, and memory per minute:

![Claim check sends, completions, backlog, instance count, CPU, and memory per minute](media/5a-timeline.png)

Completions per minute stayed far below sends:

![Claim check completions per minute far below sends](media/5a-claim-check-throughput.png)

The queue backlog rose to about 750 messages:

![Claim check queue backlog rising to about 750 messages](media/5a-claim-check-queue-backlog.png)

### Why

- No run ended after 08:32:44 even though runs kept starting until 08:50. The app held about
  2.7 GB from the first minutes of the load and one instance stopped sending telemetry at
  08:47. The trigger took 10 messages at a time with no concurrency limit, and each run read a
  1-5 MB blob into a stateful run, which stores the action outputs. Memory, not Service Bus,
  was the limit.
- The claim check kept the queue small and sent no message near a size limit, but it did not
  remove the work: the workflow still loaded the full payload. To benefit, pass the blob
  reference to the child (or stream it to its destination) instead of the content.
- The blob calls themselves were cheap (Delete_blob p50 0.4 s). The p95 of about 27-29 s on
  each blob action came from the busy host, not from Storage.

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

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 04-large-messages-claim-check** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-04-large-messages-claim-check` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 04-large-messages-claim-check
.\scripts\Deploy-Dashboard.ps1 -Pattern 04-large-messages-claim-check
```

## Notes

- Smoke run `run-20261122-080927` failed on `createArray()` with no arguments. Use
  `json('[]')` for an empty array.
- During the smoke run the host restarted twice (08:16:49 and 08:19:09) with memory near
  2.7 GB.
- The built-in AzureBlob `readBlob` buffers the whole blob in memory
  (`AzureBlobServiceOperationProvider.cs`); its 200 MB limit applies only to extract-archive.
- `setup.ps1` sets the `blob_endpoint` app setting because the kit Bicep does not.
- Queries: `queries/runs-by-workflow.kql`, `queries/actions-by-workflow.kql`,
  `queries/host-restarts.kql`, `queries/size-memory-errors.kql`, plus the kit queries in
  `scripts/queries/`.

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 04-large-messages-claim-check -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-04-large-messages-claim-check
```
