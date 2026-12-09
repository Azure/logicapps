"""Compare a send record with Cosmos documents for one test tag.

Usage: python check-session-load.py <cosmosEndpoint> <sent.json> <out.json>

Counts per-key inversions, missing messages, redeliveries, latency and per-minute rates.
"""
import json, os, sys
from collections import defaultdict
from datetime import datetime

# CLI2 Python ignores PYTHONPATH, so add the kit's library folders here.
KIT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
for folder in ("pylib", "pylib-cosmos"):
    sys.path.insert(0, os.path.join(KIT_ROOT, ".tools", folder))
# The kit's pylib folder doesn't include azure-cosmos. Point COSMOS_PYLIB at a folder that does.
if os.environ.get("COSMOS_PYLIB"):
    sys.path.insert(0, os.environ["COSMOS_PYLIB"])
for name in [n for n in sys.modules if n == "azure" or n.startswith("azure.")]:
    del sys.modules[name]
from azure.cosmos import CosmosClient
from azure.identity import AzureCliCredential

ENDPOINT = sys.argv[1]


def ts(value):
    value = value.replace("Z", "+00:00")
    if "." in value:
        head, rest = value.split(".", 1)
        frac = rest
        tz = ""
        for sep in ("+", "-"):
            if sep in rest:
                frac, tz = rest.split(sep, 1)
                tz = sep + tz
                break
        value = f"{head}.{frac[:6].ljust(6, '0')}{tz}"
    return datetime.fromisoformat(value).timestamp()


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    return values[min(len(values) - 1, int(round(p / 100 * (len(values) - 1))))]


sent = json.load(open(sys.argv[2]))
tag = sent["tag"]
container = CosmosClient(ENDPOINT, AzureCliCredential()).get_database_client("msgpat").get_container_client("items")
rows = list(container.query_items(
    "SELECT c.key, c.seq, c.processedAtUtc, c.deliveryCount, c.runId, c.sentAtUtc, c.enqueuedTimeUtc FROM c "
    "WHERE c.pattern = '05-strict-order-sessions' AND STARTSWITH(c.key, @tag)",
    parameters=[{"name": "@tag", "value": tag + "-"}], enable_cross_partition_query=True))

done = {(r["key"], int(r["seq"])): r for r in rows}
sent_by_key = defaultdict(list)
for s in sent["sent"]:
    sent_by_key[s["key"]].append(s)

inversions = 0
inv_keys = []
for key in sent_by_key:
    docs = sorted([r for r in rows if r["key"] == key], key=lambda r: r["processedAtUtc"])
    k = sum(1 for a, b in zip(docs, docs[1:]) if int(b["seq"]) < int(a["seq"]))
    if k:
        inv_keys.append(key)
    inversions += k

missing = [(s["key"], s["seq"]) for s in sent["sent"] if (s["key"], s["seq"]) not in done]
missing_by_key = defaultdict(list)
for key, seq in missing:
    missing_by_key[key].append(seq)
# A key is "held" if its missing seqs start at the first failure and run to the end.
held = {}
for key, seqs in missing_by_key.items():
    allseqs = sorted(s["seq"] for s in sent_by_key[key])
    first = min(seqs)
    held[key] = {"firstMissing": first, "missing": len(seqs), "contiguousToEnd": sorted(seqs) == [s for s in allseqs if s >= first]}

lat = [ts(r["processedAtUtc"]) - ts(r["sentAtUtc"]) for r in rows if r.get("sentAtUtc")]
busy = sent["busy"]
busy_lat = [ts(r["processedAtUtc"]) - ts(r["sentAtUtc"]) for r in rows if r["key"] == busy]
proc = sorted(ts(r["processedAtUtc"]) for r in rows)
busy_proc = sorted(ts(r["processedAtUtc"]) for r in rows if r["key"] == busy)
per_min = defaultdict(lambda: [0, 0])
t0 = sent["start"]
for r in rows:
    m = int((ts(r["processedAtUtc"]) - t0) // 60)
    per_min[m][0] += 1
    if r["key"] == busy:
        per_min[m][1] += 1
sent_per_min = defaultdict(lambda: [0, 0])
for s in sent["sent"]:
    m = int((ts(s["sentAtUtc"]) - t0) // 60)
    sent_per_min[m][0] += 1
    if s["key"] == busy:
        sent_per_min[m][1] += 1

failed_sent = [s for s in sent["sent"] if s["fail"]]
fail_outcomes = []
for s in failed_sent:
    d = done.get((s["key"], s["seq"]))
    fail_outcomes.append({"key": s["key"], "seq": s["seq"], "fail": s["fail"], "processed": bool(d), "deliveryCount": d and d["deliveryCount"]})

result = {
    "tag": tag,
    "sent": len(sent["sent"]),
    "keys": len(sent_by_key),
    "busySent": len(sent_by_key[busy]),
    "processed": len(rows),
    "inversions": inversions,
    "keysWithInversions": inv_keys[:10],
    "missing": len(missing),
    "keysWithMissing": {k: v for k, v in list(held.items())[:20]},
    "redelivered": sum(1 for r in rows if int(r.get("deliveryCount") or 1) > 1),
    "latencySec": {"p50": pct(lat, 50), "p95": pct(lat, 95), "p99": pct(lat, 99), "max": max(lat) if lat else None},
    "busyLatencySec": {"p50": pct(busy_lat, 50), "p95": pct(busy_lat, 95), "max": max(busy_lat) if busy_lat else None},
    "sendSeconds": sent["end"] - sent["start"],
    "processSpanSec": (proc[-1] - proc[0]) if proc else None,
    "lastProcessedAfterStartSec": (proc[-1] - t0) if proc else None,
    "busyProcessSpanSec": (busy_proc[-1] - busy_proc[0]) if busy_proc else None,
    "perMinute": {m: {"processed": v[0], "busyProcessed": v[1], "sent": sent_per_min[m][0], "busySent": sent_per_min[m][1]} for m, v in sorted(per_min.items())},
    "failures": fail_outcomes,
}
json.dump(result, open(sys.argv[3], "w"), indent=1, default=str)
print(json.dumps({k: v for k, v in result.items() if k not in ("perMinute", "failures")}, indent=1, default=str))
print("failures:", json.dumps(fail_outcomes))
