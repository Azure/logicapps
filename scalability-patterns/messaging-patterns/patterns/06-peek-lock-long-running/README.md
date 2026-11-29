# Process long-running work and handle redelivery

Docs page: [Process long-running work and handle redelivery](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-06-peek-lock-long-running).

## What it shows

Each message starts about three minutes of work. The sample compares three ways to keep the
message from being lost or delivered twice while that work runs:

1. **Settle early.** A Stateful workflow with a `splitOn` Service Bus trigger takes the message
   from `orders-early` and settles it at once. The run then owns the work and its recovery: it
   waits three minutes and calls `Process_order`. Use this design when run history or a work
   record gives you an adequate recovery path. Service Bus can't deliver the message again.
2. **Hold the lock.** A Stateless workflow takes a batch of up to 20 messages from `orders-lock`
   in peek-lock mode. For each message it makes four 40-second HTTP calls to a Stateful
   `slow-downstream` workflow and renews the lock after each call. It then completes the message,
   or abandons it on failure. The queue lock is one minute, so the run must renew it.
3. **Hold the lock, Stateful.** A Stateful workflow with a `splitOn` peek-lock trigger takes
   each message from `orders-lock-stateful` into its own run. Two branches run in parallel: one
   makes the same four 40-second calls, and an Until loop renews the lock every 30 seconds until
   the work finishes. If a renewal fails, the loop sets `lockHeld` to false and stops. The run
   then completes the message, or abandons it on failure, only if it still holds the lock. If the
   lock is lost, the run leaves the message unsettled, and Service Bus delivers it again, so the
   work must be safe to repeat. Use this design when you need Service Bus redelivery.
   Stateful settle and renew actions need VNet integration and `vnetPrivatePortsCount` of 2 or
   more; `Set-VnetPorts.ps1` sets both.

## Flow

```text
Settle early (long-running-settle-early, Stateful)
  orders-early --splitOn trigger (message settled)--> Wait 3 min --> Process_order

Hold the lock (long-running-peeklock-stateless, Stateless)
  orders-lock --peek-lock batch (<=20)--> For_each (concurrency 20)
     4 x [ HTTP POST slow-downstream (Wait 40 s) --> Renew_lock ]
     --> Process_order --> Complete_message  (Abandon_message on failure)

Hold the lock, Stateful (long-running-peeklock-stateful, Stateful, VNet ports >= 2)
  orders-lock-stateful --peek-lock splitOn trigger (one run per message)-->
     Set status = Running, lockHeld = true, then in parallel:
       Process_message:
         Claim_work: create Cosmos item work-<messageId> (no upsert)
           created  --> 4 x HTTP POST slow-downstream (Wait 40 s) --> Process_order
                        --> Mark_work_done (status = Done)
           409      --> Wait_for_owner: read the item every 15 s, up to 15 min, until Done
                        --> skip Process_order (outcome DuplicateSkipped)
         --> Set status (Succeeded only if the work is done or skipped as a duplicate)
       Keep_lock_alive: Until status <> Running or not lockHeld
         [ Wait 30 s --> Renew_lock --(fails)--> Mark_lock_lost (lockHeld = false) ]
     --> Settle_message: if lockHeld
           Complete_message  (Abandon_message on failure)
         else
           leave unsettled; Service Bus delivers the message again after the lock expires
```

### Workflow diagrams

Settle early: the trigger completes the message, and the run waits 3 minutes and processes the order.

![Settle-early workflow](media/7-workflow-long-running-settle-early.png)

Hold the lock, Stateful: the design that the docs page describes. The **Process message** scope
does the work, while the **Until: Keep lock alive** loop on a parallel branch renews the lock
every 30 seconds. The run completes or abandons the message only if it still holds the lock.

![Stateful hold-the-lock workflow with a parallel Until loop that renews the lock every 30 seconds](media/7-workflow-long-running-peeklock-stateful.png)

Hold the lock, Stateless: the comparison workflow. It renews the lock in sequence after each
call, not on a parallel branch.

![Stateless hold-the-lock workflow that renews the lock after each call](media/7-workflow-long-running-peeklock-stateless.png)

## Settings (`params.json`)

| Setting | Value | Why |
|---|---|---|
| Plan | WS1, min 1, max 20 workers | Shared kit default. |
| Service Bus | Standard | Lock duration up to 5 minutes. |
| `orders-early` | lock PT5M, max delivery 10 | Lock only matters until the trigger settles it. |
| `orders-lock` | lock PT1M, max delivery 10 | Forces the run to renew the lock. |
| `orders-lock-stateful` | lock PT1M, max delivery 10 | Same as `orders-lock`, for the Stateful run. |
| VNet integration | `vnet-msgpat-7longrunning`, `vnetPrivatePortsCount` 2 | Stateful renew, complete and abandon fail without it. Set by `Set-VnetPorts.ps1`. |
| `host.json` | `maxMessageBatchSize` 20, `prefetchCount` 0, `maxAutoLockRenewalDuration` 00:05:00 | No prefetch, so messages do not sit locked in a buffer. |
| `loadTest` | `orders-early`, 2 msgs x 1/s for 5 min | Run 1. Runs 2 and 3 used 1 msg x 1/s for 3 min on `orders-lock` and `orders-lock-stateful`. |
| `drainMinutes` | 8 | Long runs need time to finish. |
| `measurement.workflowName` | `long-running-settle-early` | Workflow that `Export-Results.ps1` reads. |

`Invoke-LoadTest.ps1` has no queue switch. To repeat run 2, set `loadTest.queueName` to
`orders-lock`, `batchSize` 1, `durationMinutes` 3 and `measurement.workflowName` to
`long-running-peeklock-stateless`, then restore the values. For run 3 use `orders-lock-stateful`
and `long-running-peeklock-stateful`.

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 06-peek-lock-long-running
```

The script creates the resource group `rg-msgpat-06-peek-lock-long-running` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders-early`, `orders-lock`, `orders-lock-stateful`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/06-peek-lock-long-running/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

After every deployment, run `.\patterns\06-peek-lock-long-running\Set-VnetPorts.ps1`.

## Run

```powershell
.\scripts\Deploy-Pattern.ps1     -Pattern 06-peek-lock-long-running
.\patterns\06-peek-lock-long-running\Set-VnetPorts.ps1                        # after every deploy
.\scripts\Invoke-LoadTest.ps1     -Pattern 06-peek-lock-long-running            # defaults from params.json
.\scripts\Export-Results.ps1     -Pattern 06-peek-lock-long-running -RunId <runId>
.\patterns\06-peek-lock-long-running\Measure-Run.ps1 -RunId <runId> -StartUtc <start> -EndUtc <end>
.\scripts\Set-PatternScale.ps1   -Pattern 06-peek-lock-long-running -Down
```

`Measure-Run.ps1` runs the queries in `queries\` (action status, in-flight runs, delivery count,
end-to-end latency by workflow, instances) and pulls memory and dead-letter metrics into
`results\06-peek-lock-long-running\<runId>\pattern7\`.

## Results

All runs: westus3, WS1 with up to 20 instances, Service Bus Standard, prefetch 0. Charts are in
`results/06-peek-lock-long-running/<runId>/`.

Workload: each message started about 3 minutes of work. The hold-the-lock queues used a 1-minute
lock, so each run had to renew it, and each message made four 40-second HTTP calls. The Stateful
workflow renewed the lock every 30 seconds in an Until loop on a parallel branch. The Stateless
workflow renewed the lock after each call.

These numbers are test observations from small runs. Each run used its own load and settings,
so read each column on its own. The columns aren't a controlled comparison, and they don't show
capacity.

| Metric | Run 1: settle early | Run 2: hold the lock, Stateless | Run 3: hold the lock, Stateful |
|---|---|---|---|
| Run id | `run-20261122-105441` | `run-20261122-111837` | `run-20261128-083205` |
| Load | 2 msg/s, 5 min (602 msgs) | 1 msg/s, 3 min (181 msgs) | 1 msg/s, 3 min (181 msgs) |
| Runs | 602 succeeded, 0 failed | 10 batch runs, 181 messages, all succeeded | 181 runs (one per message), all succeeded |
| Throughput | about 2 msg/s | 0.26 msg/s | 0.52 msg/s |
| Run duration p50 / p99 | 181.9 s / 182.0 s | 177.0 s / 186.6 s | 183 s / 189 s |
| End-to-end p50 / p95 / p99 | 182.5 s / 183.0 s / 183.1 s | 443.6 s / 527.8 s / 540.8 s | 164 s / 171 s / 175 s |
| Peak runs in flight | 364 | 5 runs (up to 100 locked messages) | 178 |
| Peak queue backlog | 0 | 180 | 161 |
| Redelivered (deliveryCount > 1) | 0 | 0 | 0 |
| Lock renewals | n/a | 724, all succeeded (p95 200 ms) | 1,086 (6 per message, every 30 s), all succeeded (p50 21 ms) |
| Dead letters | 0 | 0 | 0 |
| Max instances | 2 | 5 | 4 |
| Plan CPU, minute average (mean / peak) | n/a | 4.5% / 29.7% | 11.1% / 37.6% |
| Plan CPU, highest per-minute max | n/a | 99% | 97% |
| Plan memory (mean / peak) | n/a | 52% / 64% | 55% / 66% |
| Max worker memory | about 317 MB | about 327 MB | about 416 MB |
| Storage transactions | n/a | 38,892 (peak 6,797/min) | not measured |

- Settling early let the app accept 2 msg/s while 364 runs waited at once on two workers. The
  queue never backed up, and end-to-end latency was the three-minute wait plus about one second.
- Holding the lock also lost nothing: no lock was lost, no message came back, and 724 renewals
  succeeded. But each Stateless run held its batch for about three minutes, so throughput fell
  to about 0.26 msg/s. Messages waited up to seven minutes in the queue before a run took them.
- Holding the lock in a Stateful workflow reached 0.52 msg/s with end-to-end p50 of 164 s on up
  to four instances. The `splitOn` trigger gives each message its own run, so up to 178 runs held
  their locks at once. The Stateless runs worked through each batch one message at a time and
  scaled out to five instances. The designs renew differently and scaled to different instance
  counts, so these runs don't rank them.
- The Until loop renewed each lock six times, 1,086 renewals in all, with no failure, no
  redelivery and no dead letter. Each run took about 20 seconds longer than its work, because
  the run settles only after the loop finishes its current 30-second wait.
- The renewal loop does not depend on how long each step takes, so it also protects work whose
  steps run longer than the lock duration.
- The broker `CompletedMessages` metric showed 141 of 181 at export time in run 2.
  `Complete_message` succeeded 181 times and the queue was empty afterwards, so the metric lagged.

### Charts

| Run | Incoming vs processing, instances, CPU and memory | Other charts |
|---|---|---|
| Run 1: settle early | n/a | [throughput](../../results/06-peek-lock-long-running/run-20261122-105441/throughput.png), [instances](../../results/06-peek-lock-long-running/run-20261122-105441/instances.png), [end-to-end latency](../../results/06-peek-lock-long-running/run-20261122-105441/e2e-latency.png) |
| Run 2: hold the lock, Stateless | [timeline](../../results/06-peek-lock-long-running/run-20261122-111837/timeline.png) | [throughput](../../results/06-peek-lock-long-running/run-20261122-111837/throughput.png), [queue backlog](../../results/06-peek-lock-long-running/run-20261122-111837/queue-backlog.png), [end-to-end latency](../../results/06-peek-lock-long-running/run-20261122-111837/e2e-latency.png) |
| Run 3: hold the lock, Stateful | [timeline](../../results/06-peek-lock-long-running/run-20261128-083205/timeline.png) | [throughput](../../results/06-peek-lock-long-running/run-20261128-083205/throughput.png), [queue backlog](../../results/06-peek-lock-long-running/run-20261128-083205/queue-backlog.png), [end-to-end latency](../../results/06-peek-lock-long-running/run-20261128-083205/e2e-latency.png) |

Completions, backlog, instances, CPU, and memory each minute when the trigger completes the message:

![Run 1: settle early timeline](media/7-timeline-settle-early.png)

Sends, completions, backlog, instances, CPU, and memory each minute for the Stateful hold-the-lock run:

![Run 3: hold the lock, Stateful timeline](media/hold-lock-stateful-timeline.png)

Sends, completions, backlog, instances, CPU, and memory each minute for the Stateless hold-the-lock run:

![Run 2: hold the lock, Stateless timeline](media/7-timeline-hold-lock.png)

End-to-end latency when the trigger completes the message, flat at about 183 seconds:

![Run 1: settle early end-to-end latency](media/7-long-running-e2e-latency-settle-early.png)

End-to-end latency for the Stateless hold-the-lock run, rising to about 9 minutes:

![Run 2: hold the lock, Stateless end-to-end latency](media/7-long-running-e2e-latency-hold-lock.png)

## Lock-loss test

The Stateful workflow has a test hook in `Renew_lock`. When the message body has
`"testForceLockLoss": true` and the delivery count is 1, the action passes a random message ID
instead of the real one. The renewal fails with a 400 error, the loop sets `lockHeld` to
`false`, and the run leaves the message unsettled. Later deliveries of the same message use the
real ID, so they renew and settle as usual. The hook passes a random message ID, not a bad lock
token, because the built-in `Renew lock` action renews by message ID and ignores the lock token.
Remove the `if()` from the `messageId` input before you use the workflow in production.

Test run: 181 messages at 1 msg/s on `orders-lock-stateful`, every tenth flagged (19 flagged).

| Metric | Result |
|---|---|
| Renewals that failed | 20: 19 forced, 1 unforced during scale-in (`ServiceOperationContextUnavailable`) |
| Runs that lost the lock and completed the message | 0 |
| Messages delivered again | 20, each with delivery count 2 |
| `Process_order` runs | 181, one for each message, none duplicated |
| Messages completed | 181 |
| Dead-lettered | 0 |

Setup: Stateful workflow with the Cosmos work record, WS1 with up to 20 instances, Service Bus
Standard, a 1-minute lock, and a maximum delivery count of 10.

Each flagged message ran twice:

1. **First delivery:** The run claimed the work record, and its first renewal failed about 30
   seconds in. The loop set `lockHeld` to `false`. The work branch went on, updated the order,
   and marked the work record done. The run didn't complete or abandon the message.
2. **Second delivery:** Service Bus delivered the message again about 60 seconds after the
   first receive, when the lock expired. `Claim_work` returned 409, because the record already
   existed. The run waited until the record showed `Done`, skipped `Process_order`, and
   completed the message.

One message without the flag also lost its lock. Its sixth renewal, about 3 minutes in, failed
with `ServiceOperationContextUnavailable` while the app scaled in from 6 instances to 2. The work
record handled it the same way: one order update and one completion.

![First deliveries, failed renewals, second deliveries with the duplicate skipped, and completions each minute](media/hold-lock-stateful-lock-loss.png)

The work record has a limit. If a run claims the record and stops before `Mark_work_done`,
later deliveries wait up to 15 minutes, then abandon the message. After 10 deliveries Service
Bus moves it to the dead-letter queue, and you must recover it by hand.

## Monitor in Application Insights

Replace the `let` values before you run these queries in **Application Insights** > **Logs**. The queries read the tracked properties `pattern`, `messageId`, `sentAtUtc`, and `deliveryCount` from the final action. Change them to match your workflow.

End-to-end latency for each workflow:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
requests
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Actions'
| extend tp = parse_json(tostring(customDimensions.trackedProperties))
| where tp.pattern == '06-peek-lock-long-running' and isnotempty(tp.sentAtUtc)
| extend workflowName = tostring(parse_json(tostring(customDimensions.resource)).workflowName)
| extend finishedAt = timestamp + totimespan(duration * 10000)
| summarize finishedAt = max(finishedAt), sentAt = min(todatetime(tp.sentAtUtc)) by workflowName, messageId = tostring(tp.messageId)
| extend e2eMs = datetime_diff('millisecond', finishedAt, sentAt)
| summarize messages = count(), p50 = percentile(e2eMs, 50), p95 = percentile(e2eMs, 95), p99 = percentile(e2eMs, 99), maxMs = max(e2eMs) by workflowName
```

Lock loss and duplicate effects in the stateful sample. Each row is a run that lost its lock or ran on a later delivery. A lost run should show `completed` as 0, and a later run should show `processed` as 0 and `completed` as 1:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let actions = requests
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Actions'
| extend r = parse_json(tostring(customDimensions.resource)), tp = parse_json(tostring(customDimensions.trackedProperties))
| where tostring(r.workflowName) == 'long-running-peeklock-stateful'
| extend actionName = tostring(r.actionName), runId = tostring(r.runId);
actions
| where actionName == 'Claim_work'
| project runId, messageId = tostring(tp.messageId), deliveryCount = toint(tp.deliveryCount)
| join kind=leftouter (actions
    | summarize lockLost = countif(actionName == 'Mark_lock_lost'), processed = countif(actionName == 'Process_order'),
        completed = countif(actionName == 'Complete_message'), skipped = countif(actionName == 'Skip_duplicate_work') by runId) on runId
| where lockLost > 0 or deliveryCount > 1
| project messageId, deliveryCount, lockLost, processed, completed, skipped
| order by messageId asc, deliveryCount asc
```

Duplicate work and messages delivered again. The query counts **Process_order** actions for each message, so a `processed` count above 1 means the work ran twice:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
requests
| where timestamp between (startTime .. endTime)
| where customDimensions.Category == 'Workflow.Operations.Actions'
| extend tp = parse_json(tostring(customDimensions.trackedProperties))
| where tp.pattern == '06-peek-lock-long-running'
| extend actionName = tostring(parse_json(tostring(customDimensions.resource)).actionName)
| where actionName == 'Process_order'
| extend workflowName = tostring(parse_json(tostring(customDimensions.resource)).workflowName)
| summarize processed = count(), maxDelivery = max(toint(tp.deliveryCount)) by workflowName, messageId = tostring(tp.messageId)
| summarize messages = count(), duplicated = countif(processed > 1), extraRuns = sum(processed - 1),
    redelivered = countif(maxDelivery > 1), maxDeliveryCount = max(maxDelivery) by workflowName
```

The [queries/](queries/) folder has more queries: [e2e-by-workflow.kql](queries/e2e-by-workflow.kql), [redelivery.kql](queries/redelivery.kql), [action-status.kql](queries/action-status.kql), [in-flight-runs.kql](queries/in-flight-runs.kql), and [instances.kql](queries/instances.kql).

## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 06-peek-lock-long-running** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-06-peek-lock-long-running` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 06-peek-lock-long-running
.\scripts\Deploy-Dashboard.ps1 -Pattern 06-peek-lock-long-running
```

## Notes

- **Stateful peek-lock needs VNet private ports.** A Stateful workflow that completes or renews
  a peek-lock message fails with `VNetPrivatePortsNotConfigured` unless the app has VNet
  integration with `vnetPrivatePortsCount` of 2 or more (`ServiceProviderActionJob.cs`).
  Without it the lock lapsed and the message came back about once a minute (delivery count 6).
  `Set-VnetPorts.ps1` creates the VNet, integrates the app and sets the ports. A Bicep deploy
  resets these settings and `SlowDownstreamUrl`, so rerun the script after every deploy.
- **Stateless runs stop at the run timeout, 5 minutes by default.** The timeout is
  configurable. Stateful runs can last much longer, so this sample uses a Stateful workflow for
  work that outlasts the stateless timeout.
- **Stateless workflows reject `Wait`** (`WorkflowRunActionTypeUnsupported`), and the
  built-in Workflow action from a Stateless parent to a Stateful child returns 202 at once.
  The sample calls the child's callback URL over HTTP so that the call blocks.
- **HTTP calls time out at 3 min 45 s** (`HttpOperation.RequestTimeout`). Raise it for slower
  calls, or use the async 202 polling or webhook pattern.
- A workflow cannot change from Stateful to Stateless in place (`InvalidFlowKind`). Use a new name.
- `maxAutoLockRenewalDuration` comes from the WebJobs Service Bus extension, not from Logic Apps
  code. It covers only the time the host holds the lock. The explicit `Renew_lock` action calls
  `RenewMessageLockAsync` in `ServiceBusServiceOperationsProvider.cs`.

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 06-peek-lock-long-running -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-06-peek-lock-long-running
```
