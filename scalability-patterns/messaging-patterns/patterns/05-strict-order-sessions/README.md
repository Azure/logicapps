# Strict order per key with Service Bus sessions

## What it shows

How a Logic Apps Standard workflow processes messages in order per key with a
session-enabled Service Bus queue, and what that order costs in throughput. Each key is a
session. Each run handles one batch from one session, writes the messages to Cosmos one at a
time, and records when it processed each one. A checker then counts ordering violations per key.

## Which workflow to use

The recommended design is `workflows\orders-strict-order-session`. It uses the session trigger
**On new messages from queue session** (`onNewMessagesFromQueueSession`), a sequential For each,
and the session actions to complete each message, abandon a failed one and close the session.

The session actions must run on the instance that holds the session. In a stateful workflow, the
app routes them there over its private ports, so the app needs VNet integration and
`vnetPrivatePortsCount` set to 2 or more. Without them, the actions fail with HTTP 400
`VNetPrivatePortsNotConfigured`, even on one instance. A stateless workflow runs its actions on the
instance that received the trigger, so it doesn't need VNet integration for these actions. The
recommended workflow is stateless; the test app had VNet integration anyway.

`reference\orders-strict-order-fn` is a stateless workflow measured on an app without VNet
integration. The first two runs measured it, before the test app had VNet integration. It uses the **When messages are available in a queue**
(`receiveQueueMessages`) trigger on the session queue and processes each batch in sequence. The
trigger settles each batch after the run finishes, so the workflow has no settle or close actions.
This test doesn't show that a stateful workflow keeps strict order with this trigger.

## Flow

```
send-session-load.py --sessionId = key--> queue "orders" (sessions)
  -> orders-strict-order-session (stateless)
       trigger: onNewMessagesFromQueueSession, recurrence 1 s, maxMessages 50, no splitOn
       Initialize_session_stopped (false)
       For_each_message_in_order (concurrency 1 = sequential):
          Until_an_earlier_message_fails (skips the rest once sessionStopped is true):
            Check_test_failure -> Simulate_downstream_failure (test messages only)
            Upsert_order (Cosmos, id "<key>-<seq>", pk "<key>", processedAtUtc = utcNow())
            completeMessageInSession
            on failure: Stop_later_messages (sessionStopped = true)
                        -> Abandon_message_in_session
            on a settle failure: Stop_after_settle_failure (sessionStopped = true)
       Close_session (runs whether the loop succeeds or fails)
```

Each message carries `key`, `seq` (1, 2, 3, ... per key) and `sentAtUtc`. Test messages can also
carry `fail`: `transient` fails while the delivery count is below 3, and `poison` always fails.

Failure policy: later messages for a key depend on earlier ones, so a failure stops the session.
The workflow skips the rest of the batch and leaves those messages unsettled, abandons the failed
message and closes the session. Service Bus delivers the session again, starting with the failed
message. After 5 deliveries it moves the message to the dead-letter queue, and the session moves on.
Session ownership and a sequential For each don't do this by themselves.

## Settings

| Setting | Value |
|---|---|
| Plan | WS1, `minimumElasticInstanceCount` 1, `maximumElasticWorkerCount` 20 (`params.json`) |
| Runtime scale monitoring | On (`functionsRuntimeScaleMonitoringEnabled` in `params.json`) |
| VNet integration | Subnet delegated to `Microsoft.Web/serverFarms`, `vnetPrivatePortsCount` 2. Set by hand; see Run. Required only for stateful workflows that use the session actions. |
| App setting | `Microsoft.Azure.Workflows.ServiceProviders.ServiceBus.MessageReceiverPoolSizePerProcessorCount` = 1024 |
| Queue `orders` | sessions on, lock 1 min, max delivery 5, 5 GB |
| Trigger | `onNewMessagesFromQueueSession`, recurrence 1 s, `maxMessages` 50 |

The pool-size setting matters with many session keys. With the default pool, the receiver for a
session left the cache before the run settled its messages, and `completeMessageInSession` failed
with "Cached session not found" or `ObjectDisposedException`. With 1024, no settle failed.

## Deploy

Install the tools in the kit [prerequisites](../../README.md#prerequisites) and sign in with `az login`. Then run from the kit root:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 05-strict-order-sessions
```

The script creates the resource group `rg-msgpat-05-strict-order-sessions` in `westus3` (`swedencentral` if that region has no capacity) and deploys [`infra/main.bicep`](../../infra/main.bicep) with the values in [`params.json`](params.json):

- A Logic App Standard app on a `WS1` plan that scales to 20 instances, with the workflows in [`workflows`](workflows).
- A Service Bus Standard namespace with the queues `orders`.
- Application Insights, a storage account, a user-assigned managed identity with the roles the app needs, a Cosmos DB account and an Azure Load Testing resource.
- The Application Insights workbook described in [Dashboard](#dashboard).

The script then deploys the workflows and writes the resource names to `results/05-strict-order-sessions/deployment.json`, which the other scripts read. Use `-SkipInfra` to deploy only the workflows, `-SkipCode` to deploy only the infrastructure, `-SkipDashboard` to skip the workbook and `-Location` to pick another region.

`main.bicep` doesn't create a virtual network. After the first deployment, add one and connect the app to it with the commands in [Run](#run).

## Run

`main.bicep` doesn't create a VNet. To match the test setup, or to run the session actions in a
stateful workflow, add one after the first deploy:

```powershell
.\scripts\Deploy-Pattern.ps1 -Pattern 05-strict-order-sessions
$rg = "rg-msgpat-05-strict-order-sessions"; $app = "<logic-app-name>"
az network vnet create -g $rg -n vnet-msgpat-strict-order --address-prefixes 10.71.0.0/16 `
    --subnet-name logicapp --subnet-prefixes 10.71.1.0/24
az network vnet subnet update -g $rg --vnet-name vnet-msgpat-strict-order -n logicapp `
    --delegations Microsoft.Web/serverFarms
az webapp vnet-integration add -g $rg -n $app --vnet vnet-msgpat-strict-order --subnet logicapp
az resource update -g $rg -n "$app/config/web" --resource-type Microsoft.Web/sites/config `
    --set properties.vnetPrivatePortsCount=2
az webapp restart -g $rg -n $app
```

Then send the load and check the result:

```powershell
$py = $env:MSGPAT_PYTHON ?? "python"   # Python 3 with the kit packages; see the kit README
.\patterns\05-strict-order-sessions\tools\Reset-Queue.ps1 -Pattern 05-strict-order-sessions
& $py .\patterns\05-strict-order-sessions\tools\send-session-load.py <namespace>.servicebus.windows.net `
    --rate 10 --minutes 6 --keys 200 --busy-share 0.2 --out sent.json
& $py .\patterns\05-strict-order-sessions\tools\check-session-load.py <cosmosEndpoint> sent.json check.json
.\scripts\Set-PatternScale.ps1 -Pattern 05-strict-order-sessions -Down
```

`send-session-load.py` sends to 200 keys plus one busy key, numbers each message per key and marks
some messages to fail. `check-session-load.py` reads the Cosmos documents for the test tag and
counts inversions, missing messages, redeliveries and latency. Both scripts add `.tools\pylib` and
`.tools\pylib-cosmos` to `sys.path` themselves, because the Azure CLI Python ignores `PYTHONPATH`.
If azure-cosmos is in another folder, set `COSMOS_PYLIB` to it.

For the receive-trigger alternative, copy `reference\orders-strict-order-fn` into `workflows\`,
use `.\scripts\Invoke-LoadTest.ps1` for the Locust load, and check order with `check-ordering.py`.

## Results

> These runs were small and used mixed settings. The numbers are observations from these tests,
> not limits of the design or how it ranks against other designs.

### Session trigger (recommended)

**Workload and goal:** `send-session-load.py` sent 10 messages a second for 6 minutes, 3,600
messages in all (run tag `5a7f6`). 200 regular keys shared 80% of the traffic. One busy key carried
the other 20%, 747 messages. Each message used its key as the session ID and carried a sequence
number per key. The script marked 18 messages to fail once or twice before they succeed, and 1
message to fail every time. The goal was zero ordering violations per key, with each failure
handled by the recovery policy below.

The workflow ran stateless on WS1 with VNet integration, 2 private ports, runtime scale monitoring
on, and a maximum of 20 instances. The **On new messages from queue session** trigger polled every
second and took up to 50 messages a run. A For each loop with concurrency 1 wrote each message to
Azure Cosmos DB, then completed it in the session. The queue's lock duration was 1 minute, and its
max delivery count was 5. `check-session-load.py` compared the Cosmos DB documents with the send
record.

**Recovery policy:** When a message failed, the workflow set a flag that skipped the rest of the
batch, abandoned the failed message, and closed the session. The skipped messages stayed
unsettled. Service Bus delivered the session again, starting with the failed message. After 5
deliveries, Service Bus moved a message that kept failing to the dead-letter queue, and the
session moved on.

| Metric | Result |
|---|---|
| Sent / processed | 3,600 / 3,599 (the poison message was dead-lettered) |
| Ordering violations | 0 across 201 keys, checked from the stored documents |
| Throughput while sending | 220 to 510 msg/min against 600 sent, about 5 msg/s on average |
| Busy key | 0 to 36 msg/min while sending, against about 125 sent; 110 to 185 msg/min after the regular keys drained |
| Drain, first send to last processed | 714 s. The busy key ran alone for about the last 4 minutes. |
| Latency p50 / p95, regular keys | 63 s / 123 s |
| Latency p50 / p95, busy key | 389 s / 413 s |
| Peak backlog | about 1,340 messages |
| Instances | 2 to 3 of 20 |
| Settle failures | 0 |
| Transient failures (18) | All processed on delivery 3, in order. Later messages for the key waited and then ran in order. |
| Poison message | Dead-lettered after 5 deliveries; its 14 later messages waited about 7 minutes, then ran in order |

Findings:

- Order held for every key through retries and the dead-lettered message.
- The busy key limited the drain. One session runs one message at a time, so it fell behind while
  the regular keys shared the instances. One transient failure held its later messages for about
  4 minutes while Service Bus redelivered the failed message. After the regular keys drained, the
  busy key alone ran at about 2 to 3 messages a second.
- The app stayed at 2 to 3 instances with a backlog of about 1,340, so processing never reached the
  send rate.

To raise throughput while keeping order:

- **Use narrower keys.** Order holds only within a key, so split a busy key into keys that need
  their own order, such as one key per order instead of one per customer. More keys let more
  sessions run at once.
- **Shorten the work for each message.** One session processes one message at a time, so the run
  duration sets the rate for each key.
- **Shorten the time a failure holds a key.** A lower max delivery count or a shorter lock duration
  on the queue moves a failing message to the dead-letter queue sooner, so later messages for the
  key wait less.

Messages sent and processed per minute, for all keys and for the busy key:

![Messages sent and processed per minute for all keys and for the busy key](media/6a-session-throughput.png)

Unprocessed messages and instance count per minute. The backlog peaks at about 1,340 messages at
minute 5 and falls to 1 by minute 11, while instances stay at 2 to 3:

![Backlog and instance count per minute](media/6a-session-backlog-instances.png)

Cumulative latency. 95% of regular-key messages were processed within about 120 seconds; most
busy-key messages took 350 to 420 seconds:

![Cumulative latency for regular keys and the busy key](media/6a-session-latency.png)

### Receive-trigger alternative

These runs measured `reference\orders-strict-order-fn`, a stateless workflow, not the session
trigger design. The test app had no VNet integration, so the workflow used **When messages are
available in a queue** (`receiveQueueMessages`) on the session-enabled queue. That trigger settles
the batch after the run finishes, so the workflow had no settle or close actions.

**Workload and goal:** Azure Load Testing (Locust, 20 users) sent batches of 5 messages, 100
messages a second for 5 minutes, about 30,000 messages over 100 keys. Each message carried a key
and a sequence number per key. The goal was zero ordering violations per key. The workflow ran
stateless on WS1: minimum 1 instance, maximum 20, prefetch 0, no `splitOn`, batch size 50, and For
each concurrency 1. Each run wrote to Azure Cosmos DB. `check-ordering.py` then counted ordering
violations per key. Run 2 also set `maxConcurrentSessions` to 32 in host.json.

| Metric | Run 1 (`run-20261122-085556`) | Run 2 (`run-20261122-093052`) |
|---|---|---|
| Messages sent | 30,090 | 30,085 |
| Peak queue backlog | 29,789 | 28,681 |
| Runs succeeded / failed | 984 / 0 | 860 / 0 |
| Throughput, whole window | 21.65 msg/s | 20.49 msg/s |
| Throughput, steady state | about 27 msg/s | about 27 msg/s |
| Run duration p50 / p95 | 789 / 974 ms | 783 / 1,011 ms |
| End-to-end latency p50 / p95 | 689 / 1,210 s | 597 / 1,040 s |
| Max instances | 1 | 1 |
| Drain (first send to last run end) | 1,390 s | 1,202 s (window closed; 5,905 left and purged) |
| Ordering violations | 0 | 0 inversions, 0 gaps, 0 redelivered |

Findings:

- Order held: zero ordering violations across all 100 keys in both runs.
- The receive-trigger setup processed about 27 messages a second against 100 sent, so the backlog
  grew to about 29,000 messages.
- Setting `maxConcurrentSessions` did not change throughput, because that setting limits only
  single-message handling, and each run wrote its messages one at a time.
- The app never scaled past one instance. It had no runtime scale monitoring.
- To raise throughput, use the session trigger design, which lets the app scale out across
  sessions, and shorten the work for each message. More instances might spread sessions, but this
  test didn't measure that.

Sends, completions, backlog, instance count, CPU, and memory per minute:

![Receive-trigger timeline per minute](media/6a-timeline.png)

Sends and completions per minute, steady at about 27 messages a second:

![Receive-trigger throughput per minute](media/6a-strict-order-throughput.png)

Session queue backlog rising to about 29,000 messages, then draining:

![Receive-trigger queue backlog](media/6a-strict-order-queue-backlog.png)

Raw run charts: `results\05-strict-order-sessions\run-*\*.png`. Ordering reports:
`results\05-strict-order-sessions\ordering-run-*.json`.

## Monitor in Application Insights

In Application Insights, on the **Logs** page, replace the `let` values before you run a query.
Set `workflow` to your workflow name, and change `Upsert_order` to the name of your write action.

Runs, writes, and instances per minute:

```kusto
let startTime = datetime(2026-01-01T00:00:00Z);
let endTime = datetime(2026-01-01T01:00:00Z);
let workflow = '<workflow-name>';
let runs = traces | where timestamp between (startTime .. endTime) | where customDimensions.Category == 'Workflow.Operations.Runs' and customDimensions.EventName == 'WorkflowRunEnd' | where tostring(parse_json(tostring(customDimensions.resource)).workflowName) == workflow | summarize runs = count() by minute = bin(timestamp, 1m);
let ups = requests | where timestamp between (startTime .. endTime) | where customDimensions.Category == 'Workflow.Operations.Actions' | where tostring(customDimensions.prop__actionName) == 'Upsert_order' or name endswith 'Upsert_order' | summarize upserts = count() by minute = bin(timestamp, 1m);
let inst = union requests, traces | where timestamp between (startTime .. endTime) | where cloud_RoleInstance != '' | summarize instances = dcount(cloud_RoleInstance) by minute = bin(timestamp, 1m);
inst | join kind=fullouter runs on minute | join kind=fullouter ups on minute
| project minute = coalesce(minute, minute1, minute2), instances, runs, upserts
| order by minute asc
```

More queries in `queries\` (`tools\Run-Queries.ps1` fills in the parameters):

- [timeline-per-minute.kql](queries/timeline-per-minute.kql): runs, Cosmos upserts and instances per minute.
- [messages-per-run.kql](queries/messages-per-run.kql): messages per run (batch size actually received).
- [runs-per-second.kql](queries/runs-per-second.kql): run starts per second.
- [actions-by-status.kql](queries/actions-by-status.kql): action counts by status.

The kit queries in `scripts\queries\` give throughput, run duration, end-to-end latency and
instance counts.
## Dashboard

`Deploy-Pattern.ps1` deploys a workbook named **Messaging pattern - 05-strict-order-sessions** that runs the queries above. In the Azure portal, open the Application Insights resource in `rg-msgpat-05-strict-order-sessions` and select **Workbooks**. Set the time range to the test window and pick the workflow.

The definition is in [`dashboard/workbook.json`](dashboard/workbook.json). After you change a query, rebuild and redeploy it:

```powershell
.\scripts\New-Dashboard.ps1 -Pattern 05-strict-order-sessions
.\scripts\Deploy-Dashboard.ps1 -Pattern 05-strict-order-sessions
```

## Notes

- Do not set `splitOn` on a session trigger. A stateless workflow rejects `splitOn`, and the
  runtime rejects `splitOn` together with Service Bus consumer actions (400 PropertyNotAllowed).
- Keep `maxMessageBatchSize` at 100 or less in a stateless workflow. A stateless For each
  allows 100 items by default; a larger batch fails the run and dead-letters the messages
  (see 6b).
- If you make `workflows\orders-strict-order-session` stateful, it needs VNet integration and
  private ports. See [Which workflow to use](#which-workflow-to-use).

## Clean up

Between runs, scale the app down to one stopped instance. Use `-Up` to restore the `params.json` values:

```powershell
.\scripts\Set-PatternScale.ps1 -Pattern 05-strict-order-sessions -Down
```

When you no longer need the sample, delete the resource group:

```powershell
az group delete --name rg-msgpat-05-strict-order-sessions
```

## Learn more

For the design, required configuration, and failure behavior, see [Process messages in strict order in Azure Logic Apps](https://learn.microsoft.com/azure/logic-apps/scalability-patterns/messaging-patterns/pattern-05-strict-order).
