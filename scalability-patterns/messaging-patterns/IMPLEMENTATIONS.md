# Pattern implementations

This page shows how each sample implements its messaging pattern. Each row comes from the sample's `workflow.json` files. Each sample's README covers deployment, the test steps, the results, the Application Insights queries, and the dashboard.

Most samples call the shared child workflow [`process-order`](shared/logicapp/process-order/workflow.json) through a **Workflow** action. The child workflow runs a Liquid transform, calls a C# custom code function, upserts the result to Azure Cosmos DB, and returns a response.

The batch samples use three workflows:

- An ingress workflow takes one message per run from Service Bus and sends it to a batch.
- A receiver workflow has a batch trigger that releases items every second, up to a set count.
- The receiver calls `process-batch-item`, which runs once for each item and calls `process-order`.

## Implementation by sample

| Sample | Pattern | Trigger | Key settings | Main actions |
|---|---|---|---|---|
| [01-parallel-max-throughput](patterns/01-parallel-max-throughput) | Process messages in parallel: maximum throughput | Service Bus receive messages | `splitOn`, no concurrency limit. A peek-lock version is included for comparison | Child workflow. Peek-lock version: child workflow, then complete or abandon |
| [01-parallel-drain-backlog](patterns/01-parallel-drain-backlog) | Process messages in parallel: drain a burst | Service Bus receive messages | `splitOn`, no concurrency limit, scale out | Child workflow |
| [01-parallel-child-workflow-type](patterns/01-parallel-child-workflow-type) | Process messages in parallel: stateless or stateful child | Service Bus receive messages | `splitOn`. One workflow calls a stateless child, the other a stateful child | Child workflow |
| [02-batch-fixed-rate](patterns/02-batch-fixed-rate) | Batch: fixed rate | Ingress: Service Bus. Receiver: batch | Release up to 50 items every second | Send to batch; receiver calls `process-batch-item` |
| [02-batch-trickle](patterns/02-batch-trickle) | Batch: trickle to a fragile downstream | Ingress: Service Bus. Receiver: batch | Release up to 5 items every second | Send to batch; receiver calls `process-batch-item` |
| [02-batch-steady-drain](patterns/02-batch-steady-drain) | Batch: drain a backlog at a capped rate | Ingress: Service Bus. Receiver: batch | Release up to 200 items every second | Send to batch; receiver calls `process-batch-item` |
| [02-batch-window](patterns/02-batch-window) | Batch: spread a backlog over a time window | Ingress: Service Bus. Receiver: batch | Release up to 17 items every second | Send to batch; receiver calls `process-batch-item` |
| [02-batch-deadline](patterns/02-batch-deadline) | Batch: finish a backlog by a deadline | Ingress: Service Bus. Receiver: batch | Two ingress and receiver pairs, each releasing up to 100 items every second | Send to batch; receiver calls `process-batch-item` |
| [02-batch-sustained-rate](patterns/02-batch-sustained-rate) | Batch: higher sustained rate with several pairs | Ingress: Service Bus. Receiver: batch | Configuration A: 4 pairs, up to 400 items each per second. Configuration B: 10 pairs, up to 500 each | Send to batch; receiver tags items and calls `process-batch-item` |
| [02-batch-vs-concurrency](patterns/02-batch-vs-concurrency) | Batch compared with trigger concurrency | Service Bus; batch | Concurrency workflow: `splitOn`, concurrency = 100. Batch workflow: 200 items every second | Child workflow; or send to batch and call `process-batch-item` |
| [03-limit-concurrent-runs](patterns/03-limit-concurrent-runs) | Limit concurrent runs | Service Bus receive messages | `splitOn`, concurrency = 10. A second workflow uses concurrency = 20 against a limited HTTP target | Child workflow; or HTTP call |
| [04-large-messages-claim-check](patterns/04-large-messages-claim-check) | Large messages: claim check (Service Bus Standard) | Service Bus receive messages | `splitOn` | Read blob → child workflow → delete blob |
| [04-large-messages-premium](patterns/04-large-messages-premium) | Large messages inline (Service Bus Premium) | Service Bus receive messages | `splitOn` | Child workflow |
| [05-strict-order-sessions](patterns/05-strict-order-sessions) | Strict order per key | Service Bus session trigger; a non-session batch version for comparison | Stateless, sequential For each | For each message in order → close session |
| [06-peek-lock-long-running](patterns/06-peek-lock-long-running) | Long-running work and redelivery | Service Bus receive messages; peek-lock versions for comparison | Settle on receive. Peek-lock versions renew the lock during the work | Wait → child workflow. Peek-lock: slow call, renew lock, complete or abandon |

## Main settings

Most samples differ in four settings:

| Setting | Options |
|---|---|
| How the trigger reads messages | One run per message (`splitOn`) or one run per batch |
| Trigger concurrency | No limit, or a fixed number of runs |
| Batch release | How many items the batch trigger releases each second, and how many ingress and receiver pairs you run |
| Workflow type | Stateful or stateless |