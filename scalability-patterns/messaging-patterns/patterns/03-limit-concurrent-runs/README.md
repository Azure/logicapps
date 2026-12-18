# Limit concurrent runs

This sample goes with the docs article [Limit concurrent runs in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-03-limit-concurrent-runs). The article explains the design and summarizes these results.

## What it shows

A downstream service accepts at most 10 calls at once. The stateful workflow
`orders-limited` reads orders from a Service Bus queue and calls that service
through the shared stateless `process-order` child. Trigger concurrency
(`runtimeConfiguration.concurrency.runs = 10`) caps how many runs are in
flight. Messages beyond the cap wait in the queue, not in the downstream service.

The test sent about 24,000 messages at about 100 msg/s, far above what 10
concurrent calls can handle. The cap held at exactly 10 throughout the run.
Queue wait time absorbed the excess load.

## Flow

```mermaid
flowchart LR
    LT[Load test<br/>~100 msg/s] --> Q[(Service Bus<br/>queue: orders)]
    Q -->|receiveQueueMessages<br/>splitOn, batch 50| T{Trigger concurrency<br/>runs = 10<br/>maximumWaitingRuns = 200}
    T -->|at most 10 in flight| W[orders-limited<br/>stateful]
    W --> C[process-order<br/>stateless child]
    C --> D[Downstream service<br/>max 10 concurrent calls]
```

## Settings (`params.json`, `host.json`, `workflow.json`)

| Setting | Value | Why |
|---|---|---|
| Plan | WS1, 1 to 3 workers | Lets the app scale out so we can see whether the cap holds per app |
| Trigger | Service Bus `receiveQueueMessages`, `splitOn` | One run per message |
| `runtimeConfiguration.concurrency.runs` | 10 | The downstream limit |
| `runtimeConfiguration.concurrency.maximumWaitingRuns` | 200 | Bounds the runs that wait in the app, so the rest stay in the queue |
| `maxMessageBatchSize` (host.json) | 50 | Messages per receive call |
| `prefetchCount` (host.json) | 0 | No messages held in the client while runs wait |
| Queue lock duration | PT5M | Longer than the worst run plus wait in the app |
| Queue max delivery count | 10 | Default dead-letter threshold |
| Child | `process-order` (same body as `01-parallel-max-throughput`) | Stands in for the downstream call |

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 03-limit-concurrent-runs
```

The script creates the resource group `rg-msgpat-03-limit-concurrent-runs` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 3 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/03-limit-concurrent-runs/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 03-limit-concurrent-runs
.\scripts\Invoke-LoadTest.ps1    -Pattern 03-limit-concurrent-runs        # defaults from params.json
.\scripts\Export-Results.ps1     -Pattern 03-limit-concurrent-runs        # KQL + metrics + charts
.\patterns\03-limit-concurrent-runs\tools\Run-Queries.ps1 -Pattern 03-limit-concurrent-runs `
    -StartUtc 2026-11-25T23:05:00Z -EndUtc 2026-11-25T23:40:00Z -RunId <run>   # concurrency and latency queries
. .\scripts\Common.ps1; & (Get-Python) .\patterns\03-limit-concurrent-runs\tools\New-LimitCharts.py results\03-limit-concurrent-runs\<run>
.\patterns\03-limit-concurrent-runs\tools\Reset-Queue.ps1 -Pattern 03-limit-concurrent-runs   # drop the leftover backlog
.\scripts\Set-PatternScale.ps1   -Pattern 03-limit-concurrent-runs -Down
```

`New-LimitCharts.py` needs matplotlib. The kit installs it in `.tools\pylib`.

## Results

The numbers below are observations from these tests with mixed settings, not
limits of the design. In all tests, the cap held. Throughput was below what the
cap allows, because receiving, settling, and polling between runs take time.
Runs in flight roughly equaled the rate at which runs started times the run
duration.

### Concurrency 10

Run `run-20261125-230803`, westus3.

**Workload and goal:** The test sent 24,090 messages at about 100 a second, far
more than 10 concurrent calls can handle. The goal was never to exceed 10 runs
in flight. The stateful workflow used trigger concurrency 10,
`maximumWaitingRuns` 200, `extensions.serviceBus.maxMessageBatchSize` 50, and
`extensions.serviceBus.prefetchCount` 0. A stateless child workflow stood in
for the target.

| Metric | Value |
|---|---|
| Messages sent | 24,090 (about 100 msg/s for about 4 minutes) |
| Runs in the 30-minute window | 2,340, all succeeded, 0 dead letters |
| Throughput | about 87 runs/min (1.45/s) on average, 1.67/s peak |
| Max runs in flight (app) | **10**; p50 9, p95 10; 0 seconds above 10 |
| Max runs in flight (one instance) | 10 |
| Run duration | p50 1,048 ms, p95 1,264 ms, p99 1,404 ms |
| Child call time | p50 211 ms, p95 292 ms |
| End-to-end latency (enqueue to run end) | p50 800 s (13.3 min), p95 1,524 s (25.4 min) |
| Peak queue backlog | 23,700 messages |
| Instances | 1 for the whole run |
| CPU | 8 to 14% average; 30 to 40% max per minute, 85% at startup |
| Memory | 50 to 56% |

The cap held for the whole test. The target saw a steady rate, and messages
waited 13 to 25 minutes in the queue. Ten runs of about 1 second each could
finish about 570 runs a minute, but the app finished about 87.

Concurrent runs, measured each second from exact run start and end times:

![Runs in flight each second, which stay at or below 10](media/concurrency.png)

Incoming rate against processing rate, and the queue backlog:

![Incoming message rate against processing rate, and the queue backlog](media/rates.png)

Instances, CPU and memory:

![Instance count, CPU, and memory during the test](media/instances-cpu-memory.png)

The kit writes more charts to the run's results folder: `throughput.png`,
`run-latency.png`, `e2e-latency.png`, `queue-backlog.png`, `instances.png` and
`failures.png`.

#### What changed and what did not

- The cap held. The app never had more than 10 runs in flight, and it was at
  9 or 10 for most of the run.
- The downstream saw a steady rate. The backlog grew to 23,700 messages and
  drained at about 87 per minute.
- Latency moved into the queue. Each run took about 1 second, but messages
  waited 13 to 25 minutes before their run finished.

### Concurrency 100

**Workload and goal:** The test sent 119,100 messages at about 500 a second for
4 minutes to a workflow with trigger concurrency 100. The app ran on the WS1
plan.

| Metric | Value |
|---|---|
| Runs | 5,976, all succeeded |
| Throughput | 5.65 runs/s mean, 6.85 peak |
| Runs in flight | max 49, p50 28 |
| Run duration p50 / p95 | 729 ms / 1,278 ms |
| Send to done p50 / p95 | 506 s / 984 s |
| Peak queue backlog | 117,489 |
| Instances | 2 |
| CPU | Plan about 18% average, 28% peak; busiest instance 87% |

In this test, the app never reached the cap of 100, so something other than the
cap limited throughput. A higher limit doesn't always mean more runs in flight.

![Concurrency 100 timeline with incoming messages, processing rate, and runs in flight](media/concurrency-100-timeline.png)

![Queue backlog during the concurrency 100 test](media/concurrency-100-backlog.png)

### Concurrency 1,000

**Workload and goal:** These tests raised `Runtime.Trigger.MaximumRunConcurrency`
to 1,000 and set trigger concurrency to 1,000. Each test sent about 120,000
messages at 200 a second for 10 minutes to a stateful workflow on exactly 2 WS3
instances. Each run waited in a Delay action, then processed the order. One
test used a 20-second Delay and the other a 120-second Delay, to see how many
slow runs the app keeps in flight.

| Metric | 20-second runs | 120-second runs |
|---|---|---|
| Runs in flight | 200 steady | 800 peak, about 700 steady |
| Throughput | 6.4 runs/s mean, 400 a minute peak | 5.5–6 runs/s, 400 a minute peak |
| Run duration p50 / p95 | 24.8 s / 28.1 s | 124.7 s p50 |
| Send to done p50 / p95 | 617 s / 1,157 s | 619 s / 1,031 s |
| Peak queue backlog | About 116,500 | About 93,000 |
| Failed runs | 0 | 0 |
| CPU | About 7% average | About 6% average |

Neither test reached the cap of 1,000. The app started about 6 runs a second in
both tests, so runs in flight equaled the start rate times the run duration:
about 6 × 25 seconds, or 150 to 200, and about 6 × 125 seconds, or about 700 to
800. Throughput stayed the same while CPU stayed low.

A higher limit let more long runs wait at the same time, but it didn't start
runs faster. Raise the limit when runs spend most of their time waiting, for
example on a slow target or a Delay, and the target can take more calls at once.

![Runs in flight, completed runs a minute, and queue depth for 20-second runs. Runs in flight stay at 200.](media/concurrency-1000-short-runs.png)

![Runs in flight, completed runs a minute, and queue depth for 120-second runs. Runs in flight stay near 800.](media/concurrency-1000-long-runs.png)

### Protect a target that rejects excess calls

This test checks the cap against a target that enforces its own limit, while
the instance count changes.

#### Setup

- `target\server.js` is a small Node app. It accepts at most `TARGET_LIMIT`
  calls at once (20) and returns HTTP 429 for any call above that. It samples
  its calls in flight every 250 ms and serves the per-second maximum, accepted,
  rejected and completed counts at `GET /stats`. Each call sleeps for the `ms`
  value in the request.
- `workflows\orders-target-limited` reads queue `orders-target` with a cap of
  20 runs (`maximumWaitingRuns` 200, `maxMessageBatchSize` 50,
  `prefetchCount` 0) and calls `TARGET_URL/work` with no retry policy, so a
  429 fails the run.
- `loadtest\send_and_poll.py` sends a fixed rate of messages. Each message
  carries a processing time from 500 to 10,000 ms (uniform, fixed seed). It
  polls queue depth and `/stats` every 15 seconds.
- `tools\New-TargetLimitCharts.py` builds the charts and summary numbers.

Host the target on its own single-instance plan (B1 here), so its counter sees
every call. Set the app setting `TARGET_URL` on the logic app.

```powershell
python .\patterns\03-limit-concurrent-runs\loadtest\send_and_poll.py `
    --namespace <ns>.servicebus.windows.net --target https://<target-app>.azurewebsites.net `
    --rate 20 --seconds 1200 --out main
```

#### Workload and goal

The test sent 24,000 messages at 20 a second for 20 minutes. With calls of
about 5.3 seconds, 20 calls at once complete about 3.8 a second, so messages
arrived about five times faster than the cap allows. The goal was to show that
the target never sees more than 20 calls at once, and never rejects a call,
while the instance count changes.

The app ran on the WS1 plan with a maximum burst of 10. It didn't scale out by
itself and stayed on 1 instance for the first 8 minutes, so the test raised the
site's minimum instance count to 3 and then 6, and later lowered it to 3 and
then 1. The platform removed instances one at a time, and the app ended on 3.

#### Results

Run on 28 November 2026, 22:52 to 23:36 UTC, westus3, WS1.

| Metric | Value |
|---|---|
| Messages sent | 24,000 (20 msg/s for 20 minutes) |
| Calls accepted and completed | 8,043 in 43.5 minutes |
| Calls rejected with 429 | **0** |
| Max calls in flight at the target | **20**; 1,671 seconds at 20, 0 seconds above |
| Call duration | p50 5.3 s, p95 9.6 s, range 0.5 to 10 s |
| Latency (send to call end, completed calls) | p50 1,263 s, p95 2,134 s |
| Peak queue backlog | 20,730 messages; 15,930 left at the end |
| Throughput | 3.06 calls/s overall; 1.4 calls/s on 1 instance; 3.4 to 3.5 calls/s on 3 or more instances |
| Instances | 1, then 3 and 6 (forced), then 5, 4 and 3 as the platform scaled in |

The cap held across every instance count. On 3 and on 6 instances, calls in
flight stayed at 20 and the call rate stayed at about 3.5 a second, close to the
3.8 a second that 20 calls of this length allow. Adding instances didn't send
more calls to the target, because the cap, not the instance count, set
throughput.

On 1 instance at the start, calls in flight rose to 20 and fell to 0 many times,
and the app averaged 1.4 calls a second. The test doesn't show whether one
instance or start-up caused this, because the app hadn't scaled back in to 1
instance when the test ended.

The backlog grew while messages arrived faster than the cap allows, so the time
from send to done grew steadily as messages waited in the queue. The latency
figures cover only the 8,043 completed calls; the 15,930 messages left in the
queue would have waited longer. To clear a backlog like this one faster, the
target must accept more calls at once. Raise the cap only to match that new
limit.

Run counts from App Insights (`WorkflowRunStart`) were 8,220 across 6
instances. That is more than the 8,043 completed calls; runs still waiting at
the end and the query window likely explain the gap.

![Calls in flight at the target each second against its limit of 20, with the instance count. Calls in flight never go above 20 while instances change.](media/target-limit-calls-instances.png)

![Queue backlog, completed calls a minute, and send-to-done p50 and p95 latency](media/target-limit-backlog-latency.png)
## Notes

- **The limit held across instances.** The target-limit test above ran on 1,
  3, 6 and then 5 to 3 instances with a cap of 20. The target never saw more
  than 20 calls at once, so the cap applied to the whole app in that test, not
  to each instance.
- **No scale-out happened.** The scale controller logged "Failed to initialize
  scale monitoring for 'orders-limited' function." The app stayed on 1 worker
  although the backlog reached 23,700. CPU stayed low, so scale-out was not
  needed for capacity. The target-limit test above forced scale-out instead.
- **Throughput is below the cap.** 10 runs of about 1.05 s each could finish
  about 570 runs per minute. The run reached about 87. Message receive, settle
  and polling time between runs are the likely cause. Raise the cap or shorten
  the run if the downstream allows it.
- **Measure concurrency with an exact sweep.** Counting runs that touch each
  `bin(1s)` overcounts. That method reported 17 in flight, while the sweep of
  start and end events reported 10. Use `queries\concurrency-per-second.kql`
  and `queries\concurrency-summary.kql`.
- **The run window was bounded.** At about 87 runs per minute the backlog
  would take about 4.5 hours to drain. The test stopped after 30 minutes, and
  `Reset-Queue.ps1` removed the remaining 21,900 messages.
- **The load started late.** The load window was 23:08 to 23:18, but Service
  Bus saw messages only from 23:12 to 23:16. `run.json` reports
  `durationMinutes` as 4.

## Monitor in Application Insights

Run these queries in **Application Insights** > **Logs**. The `queries` folder
has the queries this sample uses:

- [`queries/concurrency-per-second.kql`](queries/concurrency-per-second.kql): runs in flight each second, from exact run start and end times.
- [`queries/concurrency-summary.kql`](queries/concurrency-summary.kql): max, p50, and p95 runs in flight, and seconds above the limit.
- [`queries/run-duration.kql`](queries/run-duration.kql): run duration percentiles.
- [`queries/e2e-latency.kql`](queries/e2e-latency.kql): time from enqueue to run end.
- [`queries/timeline-per-minute.kql`](queries/timeline-per-minute.kql): runs started and completed each minute.

`tools\Run-Queries.ps1` runs them for a time window.

### Estimate runs in flight from run end events

This query rebuilds each run from its end event and duration, then counts runs
in flight in every second of the time range. Replace the `let` values before you
run it. `lookahead` includes runs that started in the range but ended after it.

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let lookahead = 1h;
let workflow = '<workflow-name>';
let limit = 10;
traces
| where timestamp between (startTime .. (endTime + lookahead))
| where customDimensions.Category == 'Workflow.Operations.Runs' and customDimensions.EventName == 'WorkflowRunEnd'
| where tostring(parse_json(tostring(customDimensions.resource)).workflowName) == workflow
| extend durationMs = todouble(customDimensions.prop__durationInMilliseconds)
| extend runEnd = timestamp, runStart = timestamp - totimespan(durationMs * 10000)
| where runStart < endTime and runEnd >= startTime
| extend sec = range(bin(max_of(runStart, startTime), 1s), bin(min_of(runEnd, endTime), 1s), 1s)
| mv-expand sec to typeof(datetime)
| summarize inFlight = count() by sec
| summarize maxInFlight = max(inFlight), p50InFlight = percentile(inFlight, 50), p95InFlight = percentile(inFlight, 95), secondsOverLimit = countif(inFlight > limit)
```

The result is an estimate:

- Runs with no end event, such as runs still in flight when you run the query, don't appear.
- A run counts in every second it touches, so values at the edges of a second can be one higher than the true count. For an exact count, use `queries/concurrency-per-second.kql` and `queries/concurrency-summary.kql`.
- Seconds with no runs in flight don't appear, so the percentiles describe only busy seconds.

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 03-limit-concurrent-runs** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-03-limit-concurrent-runs` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 03-limit-concurrent-runs
.\scripts\Deploy-Dashboard.ps1 -Pattern 03-limit-concurrent-runs
```

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 03-limit-concurrent-runs -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-03-limit-concurrent-runs
```
