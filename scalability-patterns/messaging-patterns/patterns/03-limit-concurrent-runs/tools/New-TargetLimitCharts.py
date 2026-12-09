"""Builds charts and summary numbers for the target-limited excess-arrival test.

Run it in the folder that holds main-start.txt, main-stats.json (target /stats),
main-instances.json (App Insights instances per minute), main-poll.jsonl and steps.txt.
Usage: python New-TargetLimitCharts.py <output-folder>
"""
import json, os, sys
from datetime import datetime, timezone
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..", ".tools", "pylib"))
import numpy as np
import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

out = sys.argv[1]
start = int(open("main-start.txt").read().strip())
stats = json.load(open("main-stats.json"))
instances = json.load(open("main-instances.json"))
poll = [json.loads(line) for line in open("main-poll.jsonl")]
steps = [line.split() for line in open("steps.txt")]
to_dt = lambda epoch: datetime.fromtimestamp(epoch, timezone.utc)

seconds = sorted(stats["seconds"])
sec_t = [to_dt(row[0]) for row in seconds]
sec_max = [row[1] for row in seconds]
inst_rows = instances["tables"][0]["rows"]
inst_t = [datetime.fromisoformat(row[0].replace("Z", "+00:00")) for row in inst_rows]
inst_n = [row[1] for row in inst_rows]
runs_by_instance = instances.get("byInstance", [])

plt.rcParams.update({"font.size": 10})
fig, ax = plt.subplots(figsize=(11, 4.8))
ax.plot(sec_t, sec_max, lw=0.6, color="tab:blue", label="Calls in flight at the target (max each second)")
ax.axhline(stats["limit"], color="tab:red", ls="--", lw=1.2, label=f"Target limit ({stats['limit']}); calls above it get HTTP 429")
ax.set_ylim(0, stats["limit"] * 1.6); ax.set_ylabel("Calls in flight at the target")
ax2 = ax.twinx(); ax2.step(inst_t, inst_n, where="post", color="tab:green", lw=2, label="Logic App instances")
ax2.set_ylim(0, max(inst_n) + 2); ax2.set_ylabel("Instances")
for name, epoch in steps:
    ax.axvline(to_dt(int(epoch)), color="grey", lw=0.6, ls=":")
lines = ax.get_legend_handles_labels(); lines2 = ax2.get_legend_handles_labels()
ax.legend(lines[0] + lines2[0], lines[1] + lines2[1], loc="upper left", fontsize=9)
ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M")); ax.set_xlabel("Time (UTC)")
ax.set_title(f"Calls in flight at the target against its limit while instances change (rejected calls: {stats['totals']['rejected']})")
fig.tight_layout(); fig.savefig(out + "/target-limit-calls-instances.png", dpi=110); plt.close(fig)

calls = np.array(stats["calls"], dtype=float)
call_end = calls[:, 0] + calls[:, 1]
minute = (call_end // 60000).astype(int)
mins = np.unique(minute)
p50 = [np.percentile(calls[minute == m, 2], 50) / 1000 for m in mins]
p95 = [np.percentile(calls[minute == m, 2], 95) / 1000 for m in mins]
done_per_min = [int((minute == m).sum()) for m in mins]
min_t = [to_dt(m * 60) for m in mins]
poll_t = [to_dt(row["t"]) for row in poll if "active" in row]
backlog = [row["active"] for row in poll if "active" in row]
fig, axes = plt.subplots(2, 1, figsize=(11, 7), sharex=True)
axes[0].plot(poll_t, backlog, color="tab:purple", label="Queue backlog (active messages)")
axes[0].set_ylabel("Messages"); axes[0].legend(loc="upper left")
b2 = axes[0].twinx(); b2.bar(min_t, done_per_min, width=0.0006, color="tab:orange", alpha=0.6, label="Calls completed a minute")
b2.set_ylabel("Calls a minute"); b2.legend(loc="upper right")
axes[1].plot(min_t, p50, label="Send to done p50"); axes[1].plot(min_t, p95, label="Send to done p95")
axes[1].set_ylabel("Seconds"); axes[1].legend(loc="upper left")
axes[1].xaxis.set_major_formatter(mdates.DateFormatter("%H:%M")); axes[1].set_xlabel("Time (UTC), by minute the call finished")
axes[0].set_title("Queue backlog, completed calls, and latency from send to target done")
fig.tight_layout(); fig.savefig(out + "/target-limit-backlog-latency.png", dpi=110); plt.close(fig)

durations = calls[:, 1] / 1000; latency = calls[:, 2] / 1000
end_epoch = max(row["t"] for row in poll)
summary = {
    "sentMessages": max(row["sent"] for row in poll),
    "accepted": stats["totals"]["accepted"], "rejected": stats["totals"]["rejected"], "done": stats["totals"]["done"],
    "maxInFlight": max(sec_max), "secondsAtLimit": int(sum(1 for value in sec_max if value >= stats["limit"])),
    "secondsAboveLimit": int(sum(1 for value in sec_max if value > stats["limit"])),
    "p50InFlight": float(np.percentile(sec_max, 50)), "p95InFlight": float(np.percentile(sec_max, 95)),
    "callDurationP50": float(np.percentile(durations, 50)), "callDurationP95": float(np.percentile(durations, 95)),
    "callDurationMin": float(durations.min()), "callDurationMax": float(durations.max()),
    "latencyP50": float(np.percentile(latency, 50)), "latencyP95": float(np.percentile(latency, 95)),
    "peakBacklog": max(backlog), "finalBacklog": backlog[-1],
    "throughputPerSecond": float(len(calls) / ((call_end.max() - calls[:, 0].min()) / 1000)),
    "maxInstances": max(inst_n), "windowUtc": [to_dt(start).isoformat(), to_dt(end_epoch).isoformat()],
    "byInstance": runs_by_instance,
}
by_phase = []
bounds = [("1 instance", start, int(steps[0][1]))] + [(f"{name}", int(steps[i][1]), int(steps[i + 1][1]) if i + 1 < len(steps) else int(end_epoch)) for i, (name, _) in enumerate(steps)]
for name, lo, hi in bounds:
    rows = [row for row in seconds if lo + 60 <= row[0] < hi]
    sel = (calls[:, 0] >= (lo + 60) * 1000) & (calls[:, 0] < hi * 1000)
    if rows:
        by_phase.append({"phase": name, "minutes": round((hi - lo) / 60, 1), "maxInFlight": max(r[1] for r in rows), "p50InFlight": float(np.percentile([r[1] for r in rows], 50)), "rejected": sum(r[3] for r in rows), "callsPerSecond": round(float(sel.sum()) / max(hi - lo - 60, 1), 2)})
summary["byPhase"] = by_phase
json.dump(summary, open("main-summary.json", "w"), indent=1, default=str)
print(json.dumps(summary, indent=1, default=str))
