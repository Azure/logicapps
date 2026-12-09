"""Draws the scale-out charts for two Logic Apps that read the same Service Bus queue.

Usage:
    python tools/New-ScaleoutCharts.py --export-a <a.csv> --export-b <b.csv> --label-a <name> --label-b <name>
        --instances-a <a-instances.csv> --instances-b <b-instances.csv> --sendlog <send.log> --poll <poll.csv>
        --out <folder> --prefix <scaleout> --title <text> [--steady-start <utc> --steady-end <utc>]

Inputs are the same as New-SustainedCharts.py, with one Cosmos export and one instances file per app.

Charts (<prefix>-rates, -backlog, -instances, -release-size .png):
    rates          incoming, total processed and per-app processed per second, 10-second average.
    backlog        orders sent but not yet processed (both apps), and Service Bus active messages.
    instances      instances per minute for each app and the total.
    release-size   items per release for each app, and releases per 10 seconds for both apps.
"""

import argparse
import os
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from importlib import import_module  # noqa: E402

base = import_module("New-SustainedCharts")
charts = base.charts
plt = charts.plt
BIN = base.BIN
COLORS = {"a": "#0078D4", "b": "#D83B01"}


def read_export(path, first, owner, app, releases):
    with open(path, newline="") as handle:
        for row in base.csv.reader(handle):
            if len(row) < 5 or not row[4]:
                continue
            processed = charts.parse_time(row[4]).timestamp()
            if row[0] not in first or processed < first[row[0]]:
                first[row[0]] = processed
                owner[row[0]] = app
            releases.setdefault((app, row[1]), []).append(processed)


def main():
    parser = argparse.ArgumentParser()
    for name in ("export-a", "export-b", "label-a", "label-b", "instances-a", "instances-b",
                 "sendlog", "poll", "out", "prefix", "title"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--steady-start")
    parser.add_argument("--steady-end")
    args = parser.parse_args()
    labels = {"a": args.label_a, "b": args.label_b}

    first, owner, releases = {}, {}, {}
    read_export(args.export_a, first, owner, "a", releases)
    read_export(args.export_b, first, owner, "b", releases)

    sends = base.read_send_log(args.sendlog)
    start = int(sends[0][0]) // BIN * BIN - BIN
    end = int(max(max(first.values()), sends[-1][0])) // BIN * BIN + BIN
    bins = list(range(start, end, BIN))
    times = [base.to_time(t) for t in bins]
    total_bins = Counter(int(t) // BIN * BIN for t in first.values())
    app_bins = {app: Counter(int(t) // BIN * BIN for key, t in first.items() if owner[key] == app) for app in "ab"}

    figure, axis = plt.subplots(figsize=(10, 4.5))
    base.shade(axis, args)
    axis.plot(times, [max(0.0, base.sent_at(sends, t + BIN) - base.sent_at(sends, t)) / BIN for t in bins],
              label="incoming (sent) msg/s", color="#5C2D91", linestyle="--")
    axis.plot(times, [total_bins.get(t, 0) / BIN for t in bins], label="processed, both apps (unique orders) msg/s",
              color="#107C10", linewidth=1.5)
    for app in "ab":
        axis.plot(times, [app_bins[app].get(t, 0) / BIN for t in bins], label=f"processed by {labels[app]} msg/s",
                  color=COLORS[app], linewidth=1, alpha=0.8)
    charts.save(figure, axis, args.out, args.prefix + "-rates", "Incoming and processing rate (10-second average)",
                "messages / second", args.title)

    backlog, total = [], 0
    for t in bins:
        total += total_bins.get(t, 0)
        backlog.append(max(0.0, base.sent_at(sends, t + BIN) - total))
    poll = sorted(base.read_rows(args.poll), key=lambda row: row["utc"])
    figure, axis = plt.subplots(figsize=(10, 4.5))
    base.shade(axis, args)
    axis.plot(times, backlog, label="sent, not yet processed (batch stores + queue)", color="#D83B01", linewidth=2)
    axis.plot([charts.parse_time(row["utc"]) for row in poll], charts.series(poll, "active"),
              label="Service Bus active messages (shared queue orders)", color="#0078D4", marker=".", markersize=3)
    charts.save(figure, axis, args.out, args.prefix + "-backlog", "Backlog", "messages", args.title)

    figure, axis = plt.subplots(figsize=(10, 4.5))
    base.shade(axis, args)
    per_app = {}
    for app in "ab":
        rows = sorted(base.read_rows(getattr(args, "instances_" + app)), key=lambda row: row["minute"])
        per_app[app] = {row["minute"]: float(row["instances"]) for row in rows}
        axis.plot([charts.parse_time(row["minute"]) for row in rows], charts.series(rows, "instances"),
                  marker=".", label=f"{labels[app]} instances", color=COLORS[app])
    minutes = sorted(set(per_app["a"]) & set(per_app["b"]))
    axis.plot([charts.parse_time(minute) for minute in minutes],
              [per_app["a"][minute] + per_app["b"][minute] for minute in minutes],
              marker=".", label="total instances", color="#5C2D91")
    axis.set_ylim(0, 105)
    charts.save(figure, axis, args.out, args.prefix + "-instances",
                "Logic App instances (App Insights role instances per minute)", "instances", args.title)

    figure, axis = plt.subplots(figsize=(10, 4.5))
    base.shade(axis, args)
    for app in "ab":
        points = sorted((min(values), len(values)) for (owner_app, _), values in releases.items() if owner_app == app)
        axis.scatter([base.to_time(t) for t, _ in points], [size for _, size in points],
                     s=4, alpha=0.35, color=COLORS[app], label=f"items per release, {labels[app]}")
    per_bin = Counter(int(min(values)) // BIN * BIN for values in releases.values())
    right = axis.twinx()
    right.plot(times, [per_bin.get(t, 0) for t in bins], color="#107C10", linewidth=1, alpha=0.8,
               label="releases per 10 s, both apps")
    right.set_ylabel("releases / 10 s")
    right.legend(loc="upper right")
    charts.save(figure, axis, args.out, args.prefix + "-release-size", "Release size", "items per release", args.title)


if __name__ == "__main__":
    main()
