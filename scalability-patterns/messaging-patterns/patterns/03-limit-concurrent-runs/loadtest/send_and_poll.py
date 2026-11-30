"""Sends orders with varied processing times at a fixed rate and polls queue depth and the target.

Usage: python send_and_poll.py --namespace <ns>.servicebus.windows.net --target https://<target-app>.azurewebsites.net --rate 20 --seconds 1200 --out main [--drain-seconds 1800]
Each message carries orderId, sentAtUtc and ms (500-10000, uniform, fixed seed).
"""
import argparse, json, os, random, sys, threading, time, urllib.request
from datetime import datetime, timezone
from azure.identity import AzureCliCredential
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.servicebus.management import ServiceBusAdministrationClient


args = argparse.ArgumentParser()
args.add_argument("--namespace", required=True)
args.add_argument("--queue", default="orders-target")
args.add_argument("--target", required=True)
args.add_argument("--rate", type=int, default=30)
args.add_argument("--seconds", type=int, default=60)
args.add_argument("--drain-seconds", type=int, default=600)
args.add_argument("--out", default="run")
options = args.parse_args()
NS, QUEUE, TARGET = options.namespace, options.queue, options.target.rstrip("/")
credential = AzureCliCredential(process_timeout=60)
sent = [0]
stop = threading.Event()

def poll():
    admin = ServiceBusAdministrationClient(NS, credential)
    with open(options.out + "-poll.jsonl", "a", encoding="utf-8") as log:
        while not stop.is_set():
            row = {"t": time.time(), "sent": sent[0]}
            try:
                props = admin.get_queue_runtime_properties(QUEUE)
                row.update(active=props.active_message_count, deadLetter=props.dead_letter_message_count)
            except Exception as ex:
                row["queueError"] = str(ex)[:200]
            try:
                stats = json.load(urllib.request.urlopen(TARGET + "/stats?since=" + str(int(time.time())), timeout=20))
                row.update(inFlight=stats["inFlight"], totals=stats["totals"])
            except Exception as ex:
                row["targetError"] = str(ex)[:200]
            log.write(json.dumps(row) + "\n"); log.flush()
            print(row, flush=True)
            stop.wait(15)

poller = threading.Thread(target=poll, daemon=True); poller.start()
rng = random.Random(42)
with ServiceBusClient(NS, credential) as client, client.get_queue_sender(QUEUE) as sender:
    start = time.time()
    for second in range(options.seconds):
        batch = sender.create_message_batch()
        for index in range(options.rate):
            body = {"orderId": f"{options.out}-{second}-{index}", "sentAtUtc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"), "ms": rng.randint(500, 10000)}
            batch.add_message(ServiceBusMessage(json.dumps(body), content_type="application/json"))
        sender.send_messages(batch); sent[0] += options.rate
        delay = start + second + 1 - time.time()
        if delay > 0: time.sleep(delay)
print("send done", sent[0], time.time() - start, flush=True)
end = time.time() + options.drain_seconds
admin = ServiceBusAdministrationClient(NS, credential)
while time.time() < end:
    time.sleep(15)
    try:
        if admin.get_queue_runtime_properties(QUEUE).active_message_count == 0:
            stats = json.load(urllib.request.urlopen(TARGET + "/stats", timeout=20))
            if stats["inFlight"] == 0: break
    except Exception:
        pass
stop.set(); time.sleep(1)
print("finished", datetime.now(timezone.utc).isoformat(), flush=True)
