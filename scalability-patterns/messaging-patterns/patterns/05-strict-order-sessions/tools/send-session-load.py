"""Paced ordered sender for the strict-order session test.

Usage: python send-session-load.py <fqdn> --rate 40 --minutes 6 --keys 200 --busy-share 0.3
       [--transient 0.004] [--poison-keys 1] [--out sent.json]
Each key gets seq 1..n in order, session_id = key. One busy key carries --busy-share of traffic.
"""
import argparse, json, os, random, sys, time, uuid
from datetime import datetime, timezone

# CLI2 Python ignores PYTHONPATH, so add the kit's library folders here.
KIT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
for folder in ("pylib", "pylib-cosmos"):
    sys.path.insert(0, os.path.join(KIT_ROOT, ".tools", folder))
from azure.identity import AzureCliCredential  # noqa: E402
from azure.servicebus import ServiceBusClient, ServiceBusMessage  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("ns"); ap.add_argument("--rate", type=float, default=40); ap.add_argument("--minutes", type=float, default=6)
ap.add_argument("--keys", type=int, default=200); ap.add_argument("--busy-share", type=float, default=0.3)
ap.add_argument("--transient", type=float, default=0.004); ap.add_argument("--poison-keys", type=int, default=1)
ap.add_argument("--out", default="sent.json"); ap.add_argument("--seed", type=int, default=7)
a = ap.parse_args()
rnd = random.Random(a.seed)
tag = uuid.uuid4().hex[:5]
regular = [f"{tag}-k{n:03d}" for n in range(a.keys)]
busy = f"{tag}-busy"
poison_keys = set(regular[:a.poison_keys])
seqs = {}
sent = []
poison_done = set()
total = int(a.rate * a.minutes * 60)
start = time.time()
tick = 1.0
with ServiceBusClient(a.ns, AzureCliCredential()) as client, client.get_queue_sender("orders") as sender:
    i = 0
    while i < total:
        due = min(total, int((time.time() - start) * a.rate) + int(a.rate * tick))
        batch = sender.create_message_batch()
        while i < due:
            key = busy if rnd.random() < a.busy_share else rnd.choice(regular)
            seq = seqs.get(key, 0) + 1; seqs[key] = seq
            fail = None
            if key in poison_keys and key not in poison_done and seq == 3:
                fail = "poison"; poison_done.add(key)
            elif rnd.random() < a.transient:
                fail = "transient"
            body = {"orderId": str(uuid.uuid4()), "key": key, "seq": seq, "pattern": "05-strict-order-sessions",
                    "sentAtUtc": datetime.now(timezone.utc).isoformat(), "note": "x" * 500}
            if fail: body["fail"] = fail
            m = ServiceBusMessage(json.dumps(body), content_type="application/json", message_id=body["orderId"], session_id=key)
            try:
                batch.add_message(m)
            except ValueError:
                sender.send_messages(batch); batch = sender.create_message_batch(); batch.add_message(m)
            sent.append({"key": key, "seq": seq, "fail": fail, "sentAtUtc": body["sentAtUtc"]})
            i += 1
        if len(batch): sender.send_messages(batch)
        time.sleep(max(0, start + (i / a.rate) - time.time()))
json.dump({"tag": tag, "busy": busy, "poisonKeys": sorted(poison_keys), "start": start, "end": time.time(), "sent": sent}, open(a.out, "w"))
print(f"tag={tag} sent={len(sent)} keys={len(seqs)} busy={seqs.get(busy)} failures={sum(1 for s in sent if s['fail'])} secs={time.time()-start:.0f}")
