# Batch sustained rate: two release configurations, one incoming rate

## What it shows

Service Bus receives a steady 1,000 msg/s for 30 minutes (15 minutes warm-up, then a
15-minute steady window). Two Logic Apps Standard apps process the same stream through the
batch trigger. They differ only in the release configuration:

- **A**: 2 ingress+receiver pairs, `messageCountLimit` 200.
- **B**: 8 ingress+receiver pairs, `messageCountLimit` 500.

The release configuration caps the processing rate:

```
max processing rate = pairs x messageCountLimit / release interval
A: 2 x 200 / ~1.58 s = ~254 msg/s
B: 8 x 500 / ~1.1 s = ~3,800 msg/s (above 1,000 msg/s)
```

**Short answer from the run:** A was capped at 254 msg/s and its backlog grew to about
1.36 million. B kept up at 1,002 msg/s with a p95 latency of 17.9 s on up to 55 instances.
See [Results: 1,000 msg/s](#results-1000-msgs).

A high-scale round at 2,000 msg/s (4 pairs x 400 against 10 pairs x 500) scaled B to 89
instances. There, ingress used 87-96% of the plan CPU, so neither configuration reached its
release ceiling while messages arrived. The release configuration sets an upper bound;
the plan must also have the CPU to ingest the incoming rate. See
[High-scale round: 2,000 msg/s](#high-scale-round-2000-msgs).

## Flow

```
Send-Rate.py (1,000 or 2,000 msg/s) --> queue "orders"
  -> orders-ingress, orders-ingress-2, ... (one per pair, stateful)
       trigger: Service Bus receiveQueueMessages (built-in), splitOn, maxMessageBatchSize 100
       Send_to_batch: SendToBatch -> matching orders-receiver-N / Batch_messages, batch "orders"
  -> orders-receiver, orders-receiver-2, ... (one per pair, stateful)
       trigger: Batch (Inline), recurrence every 1 s, messageCountLimit 400 (A) or 500 (B)
       Tag_items: adds releaseId and receiver to each item
       Process_batch: calls process-batch-item (DisableAsyncPattern, waits)
  -> process-batch-item (stateful)
       trigger: Request, splitOn items -> one run per message
       Process_order: calls child "process-order" (tracked properties for latency)
  -> process-order (stateless)
       writes the order to Cosmos DB with its messageId, releaseId and receiver
```

`Build-BatchApp.ps1` builds the pairs for each configuration.
## How it works

1. Each ingress workflow reads the shared queue and sends each message to its own receiver's
   batch. All pairs compete for the same queue, so the load splits across them.
2. Each batch trigger has one release schedule. It releases at most `messageCountLimit`
   messages about every 1.1 s, even with a 1 s recurrence and a 100 ms release job.
3. More pairs give more release schedules, so the ceiling grows with the pair count.
4. The ingress run completes the Service Bus message when it starts. A backlog above the
   release ceiling therefore sits in the batch store, not in Service Bus.

## Settings

### Host settings (`host.json` -> `extensions.workflow.Settings`)

| Setting | Value | Why |
|---|---|---|
| `Runtime.BatchConfiguration.MinimumRecurrenceInterval` | `00:00:01` | Allow a 1 s release recurrence |
| `Runtime.BatchConfiguration.AllowMessageCountInRecurrence` | `true` | Allow `messageCountLimit` in the recurrence |
| `Runtime.FlowBatchTriggerReleaseJob.ExecutionInterval` | `00:00:00.100` | Check for due releases every 100 ms |
| `Runtime.FlowBatchTriggerPushJob.ExecutionInterval` | `00:00:01` | Push released batches every second |
| `Runtime.FlowBatchTriggerPushJob.DisableSafetyLimitsRelease` | `true` | Do not release early on the safety limits |
| `Runtime.ScaleUnitsCount` | `6` | Spread run storage over 6 storage accounts |
| `Jobs.NumPartitionsInJobTriggersQueue` | `8` | More job trigger partitions |
| `Runtime.Trigger.MaximumRunConcurrency` | `10000` | Do not cap runs per trigger |
| `Runtime.FlowTriggerDispatchingJob.MessageProcessingConcurrencyLimit` | `32` | Trigger dispatch concurrency |
| `JobResourceGovernance.WorkerPulsationsThrottling.*` | `55` / `75` | CPU throttling band |

`Runtime.ScaleUnitsCount` 6 needs one extra storage account per scale unit, set in the app
settings `CloudStorageAccount.Workflows.ScaleUnitsDataStorage.CU00.ConnectionString` to
`CU05`. Without them the host stays in the Error state.

### Other settings (same for A and B)

| Setting | Value |
|---|---|
| Plan | WS3, `minimumElasticInstanceCount` 10, `maximumElasticWorkerCount` 100, `functionAppScaleLimit` 100, runtime scale monitoring on |
| Service Bus | Premium, 4 messaging units (8 in the high-scale round) |
| Queue `orders` | lock 5 min, max delivery 10, 80 GB, no sessions |
| host.json | `extensions.serviceBus.maxMessageBatchSize = 100`, `prefetchCount = 0` |
| Load | Fixed rate (1,000 msg/s, or 2,000 msg/s in the high-scale round): 900 s warm-up, then 900 s steady window |
| Region | westus3 |
| Downstream | Cosmos DB, autoscale up to 40,000 RU/s, written by `process-order` |

## Results: 1,000 msg/s

Run `run-20261128-084618`, sending from 08:46:18 to 09:16:18 UTC. Files are in
`results/02-batch-sustained-rate/run-20261128-084618/config-a/` and `config-b/`.

This round used 2 pairs x 200 (A) and 8 pairs x 500 (B), Service Bus 4 messaging units, and
`Send-Rate.py` with 16 processes at 1,000 msg/s.

| Metric | A: 2 pairs x 200 | B: 8 pairs x 500 |
|---|---|---|
| Messages sent | 1,799,952 | 1,799,942 |
| Incoming rate, steady window | 1,000 msg/s | 999.5 msg/s |
| Processing rate, steady window | **253.8 msg/s** | **1,001.8 msg/s** |
| Processed by the end | 865,422 (stopped at 09:44:18) | 1,799,942 (all, done at 09:16:46) |
| Left unprocessed | 934,530, all in the batch store | 0 |
| Peak backlog | about 1.36 million at the end of sending | about 32,000 in warm-up, 7,000-10,000 in steady |
| Releases | 4,328, always 200 messages | 9,983, mean 181, max 500 unique messages |
| Release interval per receiver | p50 1.30 s, p95 4.16 s | p50 1.06 s, p95 4.03 s |
| Latency, steady window (send to done) | none finished; backlog is first in, first out | p50 6.6 s, p95 17.9 s |
| Latency, all processed messages | p50 1,321 s, p95 2,504 s | p50 9.5 s, p95 36.4 s |
| Max instances | 22 | 55 |
| Plan CPU, steady window | average 74%, max 100% | average 55%, max 100% |
| Failed runs | 0 | 0 |
| Duplicates | 36 | 3,520 (0.2%) |

### Charts

Configuration A (2 pairs x 200):

![A rates](media/sustained-a-rates.png)
![A backlog](media/sustained-a-backlog.png)
![A instances](media/sustained-a-instances.png)
![A release size](media/sustained-a-release-size.png)

Configuration B (8 pairs x 500):

![B rates](media/sustained-b-rates.png)
![B backlog](media/sustained-b-backlog.png)
![B instances](media/sustained-b-instances.png)
![B release size](media/sustained-b-release-size.png)

### Why each configuration gets its rate

- **A is capped by releases.** Each release is full at 200 messages. Two receivers release
  about every 1.3 s at the median, with some longer gaps, so the rate is about
  2 x 200 / 1.58 s average = 254 msg/s. CPU was not the limit: the app scaled down while the
  backlog grew.
- **B is not capped by releases.** Its ceiling is about 3,800 msg/s, so releases are partial
  (mean 181 of 500) and carry whatever has arrived. B runs at the incoming rate and uses more
  instances because it does about four times the work per second.

## High-scale round: 2,000 msg/s

This round used 4 pairs x 400 (A) and 10 pairs x 500 (B) and Service Bus 8 messaging units.
Run `run-20261128-101329`, sending from 10:13:42 to 10:43:42 UTC. The steady window is
10:28:42-10:43:42. Files are in `results/02-batch-sustained-rate/run-20261128-101329/config-a/`
and `config-b/`. The apps were stopped at 11:08:11; the backlog left in the batch store was
cleared afterwards.

| Metric | A: 4 pairs x 400 | B: 10 pairs x 500 |
|---|---|---|
| Messages sent | 3,599,873 | 3,599,873 |
| Incoming rate, steady window | 2,000 msg/s (sender held the rate) | 2,000 msg/s (sender held the rate) |
| Release ceiling | about 1,050 msg/s | about 4,500 msg/s |
| Processing rate, warm-up | 9.3 msg/s | 28.5 msg/s |
| Processing rate, steady window | **4.0 msg/s** | **150.8 msg/s** |
| Processing rate, after sending (24.5 min) | 462 msg/s average, at the ceiling from about 10:57 | 695 msg/s average |
| Peak processing rate (1 min) | 1,083 msg/s at 11:02 | 1,808 msg/s at 10:44 |
| Processed by the stop | 735,158 unique | 1,202,556 unique |
| Left unprocessed | about 2.86 million, in the batch store | about 2.40 million, in the batch store |
| Service Bus backlog | near 0 (ingress completes messages on start) | near 0 |
| Releases | 1,858, mean 397, p50 400 | 3,576, mean 339, p50 353 |
| Releases, steady window | 8, mean 403 | 277, mean 500 |
| Release interval per receiver | p50 1.23 s, p95 7.4 s | p50 2.76 s, p95 22 s |
| Latency, steady window (send to done) | p50 2,146 s, p95 2,355 s | p50 1,654 s, p95 2,186 s |
| Latency, all processed messages | p50 2,608 s, p95 3,028 s | p50 1,772 s, p95 2,578 s |
| Max instances | 38 | **89** |
| Plan CPU while sending | 87-96% | 87-96% |
| Failed runs | 0 | 0 |
| Duplicates | 1,735 (0.2%) | 11,095 (0.9%) |

Instances over time (max per 5 minutes, starting at 10:10):

| Config | 10:10 | 10:15 | 10:20 | 10:25 | 10:30 | 10:35 | 10:40 | 10:45 | 10:50 | 10:55 | 11:00 | 11:05 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 10 | 22 | 25 | 23 | 35 | 38 | 32 | 38 | 37 | 35 | 35 | 36 |
| B | 15 | 34 | 46 | 59 | 60 | 70 | 73 | 89 | 85 | 85 | 85 | 85 |

### High-scale charts

Configuration A (4 pairs x 400):

![A rates](../../results/02-batch-sustained-rate/run-20261128-101329/config-a/charts/sustained-a-rates.png)
![A backlog](../../results/02-batch-sustained-rate/run-20261128-101329/config-a/charts/sustained-a-backlog.png)
![A instances](../../results/02-batch-sustained-rate/run-20261128-101329/config-a/charts/sustained-a-instances.png)
![A release size](../../results/02-batch-sustained-rate/run-20261128-101329/config-a/charts/sustained-a-release-size.png)

Configuration B (10 pairs x 500):

![B rates](../../results/02-batch-sustained-rate/run-20261128-101329/config-b/charts/sustained-b-rates.png)
![B backlog](../../results/02-batch-sustained-rate/run-20261128-101329/config-b/charts/sustained-b-backlog.png)
![B instances](../../results/02-batch-sustained-rate/run-20261128-101329/config-b/charts/sustained-b-instances.png)
![B release size](../../results/02-batch-sustained-rate/run-20261128-101329/config-b/charts/sustained-b-release-size.png)

The incoming rate and the backlog come from the sender log, because App Insights only has
the send time of messages that were processed.

### High-scale round: why each configuration gets its rate

- **While sending, ingress takes the CPU.** Each message costs an ingress run and a
  `SendToBatch` call before any release happens. At 2,000 msg/s that kept the plan at
  87-96% CPU on both apps. Release jobs ran late (B's release interval p95 was 22 s) and the
  released child runs waited, so both apps processed far below their ceilings.
- **The scale controller does not see the batch store.** Ingress completes the Service Bus
  message when it starts, so the queue stayed near empty while millions of messages waited
  in the batch store. Scaling followed CPU, not the backlog. B, with more trigger and child
  work, reached 89 instances; A reached 38.
- **A is capped by releases once CPU frees up.** After sending stopped, A's releases were
  full (400) and came about every 1.5 s per receiver, so A held about 4 x 400 / 1.5 s =
  1,050 msg/s until it was stopped.
- **B is capped downstream.** B's ceiling is about 4,500 msg/s, but the child workflow
  writes each order to Cosmos DB at up to 40,000 RU/s. Cosmos DB throttled B (about 3.6
  million 429 responses per 5 minutes at the peak), and B averaged 400-1,000 msg/s with a
  1,808 msg/s peak minute.

## Scale out across apps

At 2,000 msg/s one app could not ingest and process at the same time. This round splits the
work across two apps on two WS3 plans. Both apps read the same `orders` queue as competing
consumers, and each runs 8 pairs x 500, the configuration that kept up at 1,000 msg/s.

![Several ingress workflows read the same queue. Each sends to its own receiver, and all receivers call the same process-batch-item workflow.](media/multiple-pairs.png)

Run `run-20261129-030607-scaleout`, sending from 03:06:07 to 03:36:07 UTC. The steady window is
03:21:07-03:36:07. Files are in `results/02-batch-sustained-rate/run-20261129-030607-scaleout/`.

Setup: Service Bus Premium, 8 messaging units. Each plan WS3, 10 minimum instances, 100
maximum, site scale limit 100, runtime scale monitoring on. Each app writes to its own Cosmos
DB container at autoscale maximum 80,000 RU/s.

| Metric | App 1 | App 2 | Total |
|---|---|---|---|
| Messages sent | | | 3,599,889 |
| Incoming rate, steady window | | | 1,999 msg/s (sender held the rate) |
| Processing rate, steady window | 524 msg/s | 1,470 msg/s | **1,994 msg/s** |
| Share of messages | 25% | 75% | |
| Drain after sending | | | 4.3 min (last message at 03:40:27) |
| Latency, steady window (send to done) | p50 5.6 s, p95 14.1 s | p50 11.6 s, p95 30.6 s | p50 9.7 s, p95 27.4 s |
| Latency, all messages | p50 5.2 s, p95 13.4 s | p50 11.4 s, p95 29.7 s | p50 9.5 s, p95 26.9 s, max 318 s |
| Releases | 10,406, mean 88 | 10,776, mean 250 | 21,182, mean 170 |
| Release interval per receiver | p50 1.13 s, p95 3.55 s | p50 0.98 s, p95 3.88 s | |
| Max instances | 29 | 72 | 99 |
| Plan CPU, steady window (mean of per-minute average) | 48% | 61% | |
| Cosmos DB normalized RU, max | 38% | 79% | 0 throttled requests |
| Service Bus backlog, steady window | | | mean about 1,350, max 2,012 |
| Failed runs | 0 | 0 | 0 |
| Duplicates | 1 | 1,244 | 1,245 (0.03%) |

Instances over time (App Insights, max per 5 minutes):

| App | 03:05 | 03:10 | 03:15 | 03:20 | 03:25 | 03:30 | 03:35 | 03:40 |
|---|---|---|---|---|---|---|---|---|
| App 1 | 21 | 24 | 27 | 23 | 20 | 29 | 29 | 14 |
| App 2 | 66 | 63 | 72 | 72 | 63 | 57 | 49 | 16 |

![Scale-out rates](media/scaleout-rates.png)
![Scale-out backlog](media/scaleout-backlog.png)
![Scale-out instances](media/scaleout-instances.png)
![Scale-out release size](media/scaleout-release-size.png)

The instance chart shows high counts before 03:06. Those instances were left from an earlier
aborted run.

### Scale out: why it keeps up

- **Two plans give ingress room.** Plan CPU stayed at 48-61% on average instead of 87-96%, so
  release jobs ran on time (release interval p95 under 4 s) and the child runs kept pace.
- **The apps do not split the load evenly.** Each app's scale controller decides on its own.
  App 2 scaled to about 2.4 times the instances of app 1 and took 75% of the messages. App 1
  still had CPU headroom, so the total did not depend on an even split.
- **Service Bus and Cosmos DB were not limits.** The namespace had 0 throttled requests and
  at most 5% CPU. Cosmos DB returned no 429 responses at 80,000 RU/s.

### Scale out: how to run

1. Pick one namespace for the shared queue. Set the second app's
   `serviceBus_fullyQualifiedNamespace` app setting to that namespace, and grant the second
   app's managed identity the Azure Service Bus Data Owner role (or Data Receiver and Data
   Sender) on it.
2. Build and deploy 8 pairs x 500 to both apps:
   `Build-BatchApp.ps1 -OutDir .\out\app-1 -Pairs 8 -Limit 500 -SourceApp <deployed app folder>`.
3. Purge the queue and clear both batch stores, then send once to the shared namespace with
   `Send-Rate.py` as in [Run](#run).
4. Run one `Poll-Batch.ps1` per app. Pass `-QueueRg <rg of the shared namespace>` for the app
   whose resource group does not hold the queue.
5. Export from each app's App Insights with `Batch-Analyze.py export`, analyze each export and
   the combined file, then draw the charts:

```powershell
python .\patterns\02-batch-sustained-rate\tools\New-ScaleoutCharts.py --export-a export-a.csv `
    --export-b export-b.csv --label-a "App 1" --label-b "App 2" --instances-a instances-a.csv `
    --instances-b instances-b.csv --sendlog send.log --poll poll-b.csv --out charts `
    --prefix scaleout --title "2 apps x 8 pairs x 500" --steady-start <start> --steady-end <end>
```

6. Restore the second app's Service Bus setting and remove the role assignment.

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 02-batch-sustained-rate -Configuration a
```

The script creates the resource group `rg-msgpat-02-batch-sustained-rate` in `westus3` and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS3` plan that scales to 100 instances, with the workflows in [`workflows-a`](workflows-a) or [`workflows-b`](workflows-b).
- A Service Bus Premium namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows, restarts the app so every instance loads them, and writes the resource names to `results/02-batch-sustained-rate/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

The sample has two configurations, and the script needs one of them. Pass `-Configuration a` for 4 pairs of up to 400 messages or `-Configuration b` for 10 pairs of up to 500 messages; see [Run](#run). The Service Bus Premium namespace runs 8 messaging units and bills by the hour, so clean up after the run.

## Run

Before each run, wait until the previous run has finished: the `orders` queue is empty and Cosmos DB stops receiving writes. The tail can last more than 30 minutes. Runs that were queued before a redeploy finish on the workflows they started with, so an overlapping run mixes the two runs' results and the two workflow versions.

Run from the kit root after the steps in [Deploy](#deploy). The values for `<ns>`, `<app>`,
`<rg>`, and `<cosmos>` (the `cosmosEndpoint` field) are in `results/02-batch-sustained-rate/deployment.json`.

```powershell
# 1. Deploy one configuration (a or b). Redeploy with -SkipInfra to switch:
.\scripts\Deploy-Pattern.ps1 -Pattern 02-batch-sustained-rate -Configuration a -SkipInfra
# 2. Send at a fixed rate and poll the queue and instances in parallel:
python .\patterns\02-batch-sustained-rate\tools\Send-Rate.py --namespace <ns>.servicebus.windows.net `
    --schedule warmup:2000:900,steady:2000:900 --pattern runa --log phases.json
.\patterns\02-batch-sustained-rate\tools\Poll-Batch.ps1 -Rg <rg> -Ns <ns> -App <app> -Out poll.csv -Minutes 60
# 3. Export the processed orders from Cosmos DB, analyze and chart:
python .\patterns\02-batch-sustained-rate\tools\Batch-Analyze.py export --endpoint <cosmos> --pattern runa `
    --since <start> --until <end> --csv export.csv
python .\patterns\02-batch-sustained-rate\tools\Batch-Analyze.py analyze --csv export.csv --phases phases.json `
    --window steady --persec persec.csv --releasecsv releases.csv --out summary.json
# Sustained-Charts.py reads <prefix>-persec.csv, -poll.csv, -instances.csv, -releases.csv,
# -phases.json and -send.log from one folder:
python .\patterns\02-batch-sustained-rate\tools\Sustained-Charts.py <run folder> <prefix> "A: 4 pairs x 400" charts sustained-a
```

To try another pair count or batch size, build the app content with `tools\Build-BatchApp.ps1`
and zip deploy it. `-SourceApp` is the staged app folder that `Deploy-Pattern.ps1` writes to
`.staging\02-batch-sustained-rate\app`:

```powershell
.\patterns\02-batch-sustained-rate\tools\Build-BatchApp.ps1 -OutDir .\out\app-c -Pairs 6 -Limit 450 `
    -SourceApp .\.staging\02-batch-sustained-rate\app
```

The Python tools need Python 3 with the packages in the kit
[prerequisites](../../README.md#prerequisites). `New-SustainedCharts.py` draws the round 1
charts from the export; `Sustained-Charts.py` draws the round 2 charts and uses the sender log
for the incoming rate.

The kit has no command to clear the batch store. Give each run its own `--pattern` tag and
time window: the export reads only orders with that tag sent in that window, so old messages
do not mix into the results. Old messages still use capacity while they release, so wait until
processed orders stop arriving before you start a run (see [Notes](#notes)).

The round 1 results used 1,000 msg/s, 2 pairs of up to 200 messages (A), 8 pairs of up to 500
(B) and 4 messaging units. The current `params.json` matches the high-scale round.

## Notes

- **B reached 89 instances, not 100.** The scale controller reacts to the Service Bus queue
  and CPU. The queue stayed near empty, so scaling followed CPU only. A, with less work per
  second, reached 38.
- **The release ceiling is an upper bound, not a guarantee.** At 2,000 msg/s ingress used
  the CPU, and neither app reached its ceiling while messages arrived. At 1,000 msg/s (round
  1) the ceilings decided the rates. Keep the incoming rate within what the plan can ingest,
  or move ingress and processing into separate apps.
- **An empty Service Bus queue does not mean the work is done.** Millions of messages waited
  in the batch store while the queue was empty. Count processed orders in App Insights.
- **Stopping the app keeps the batch store.** Remaining messages release again when the app
  starts. Use a new `--pattern` tag for each run so old messages do not mix into the results.
- **Large releases can duplicate messages.** B had 0.9% duplicates in round 2 and 0.2% in
  round 1. Make the downstream idempotent.
- **Size the downstream for the ceiling.** B's drain was limited by Cosmos DB throttling,
  not by releases.
- Release intervals have a long tail on both configurations. Plan capacity from the measured
  interval, not the 1 s recurrence.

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

This sample has no separate query files. It uses the queries above and the analysis scripts described in [Run](#run).

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 02-batch-sustained-rate** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-02-batch-sustained-rate` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 02-batch-sustained-rate
.\scripts\Deploy-Dashboard.ps1 -Pattern 02-batch-sustained-rate
```

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 02-batch-sustained-rate -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-02-batch-sustained-rate
```

Scaling down doesn't stop Service Bus Premium billing. Delete the namespace or the resource group when the run ends.

## Related documentation

For the design, required settings, and a summary of these results, see [Pace message releases with the batch trigger](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-02-batch-trigger).
