"""Check a Live DJ play log against the song picking rules.

Usage (Windows PowerShell, in the repo folder):
    builder\\.venv\\Scripts\\python.exe builder\\check_log.py "$env:USERPROFILE\\Downloads\\play-log-....csv"
"""
import csv
import json
import re
import sys
import unicodedata
from datetime import datetime
from pathlib import Path

LIB = Path(__file__).parent / "data" / "library.json"
WINDOWS = [0.04, 0.08, 0.12]
GAP = 10


def norm_artist(a):
    a = unicodedata.normalize("NFKD", (a or "").lower())
    a = "".join(c for c in a if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "", re.sub(r"^the\s+", "", a))


def tempo_distance(bpm, ref):
    return min(abs(bpm - t) / t for t in (ref, ref * 2, ref / 2))


def when(r):
    return datetime.fromisoformat(r["time"].replace("Z", "+00:00"))


def main(path):
    rows = list(csv.DictReader(open(path, encoding="utf-8-sig")))
    plays = [r for r in rows if r["artist"]]
    notes = [r["note"] for r in rows if not r["artist"] and not re.match(r"(Paused|Resumed after)", r["note"])]
    lib = json.load(open(LIB, encoding="utf-8"))
    pairs = {a: b for a, b in lib["pairs"]}
    problems = []
    feel_closest = []

    seen = set()
    for i, r in enumerate(plays):
        label = f'#{i + 1} {r["artist"]} - {r["title"]}'
        if r["id"] in seen:
            problems.append(f"{label}: repeat in this session")
        seen.add(r["id"])
        if i == 0:
            continue
        prev = plays[i - 1]
        partner = pairs.get(prev["id"])
        if partner and partner not in {p["id"] for p in plays[:i]} and r["id"] != partner:
            problems.append(f"{label}: should have been the Back to Back partner of {prev['title']}")
        if r["pair"] == "yes":
            continue
        recent = [norm_artist(p["artist"]) for p in plays[max(0, i - GAP):i]]
        if norm_artist(r["artist"]) in recent:
            ago = recent[::-1].index(norm_artist(r["artist"])) + 1
            problems.append(f"{label}: artist played {ago} songs ago (gap used {r['gap']})")
        aim = float(r["aim"] or prev["bpm"])
        d = tempo_distance(float(r["bpm"]), aim)
        if r["window"] and d > float(r["window"]) + 0.001:
            problems.append(f"{label}: {d:.1%} from aim {aim}, outside its {float(r['window']):.0%} window")
        try:
            limit = float(r.get("feel") or "")
        except ValueError:
            limit = None      # "closest" or empty
        if limit is not None and r.get("energy") and prev.get("energy") and r.get("acoustic") and prev.get("acoustic"):
            f = max(abs(float(r["energy"]) - float(prev["energy"])), abs(float(r["acoustic"]) - float(prev["acoustic"])))
            if f > limit + 0.001:
                problems.append(f"{label}: feel {f:.2f} from the last song, over its {limit} limit")
        if r.get("feel") == "closest":
            feel_closest.append(label)
        if not r["window"]:
            problems.append(f"{label}: nothing fit 12%, closest tempo used ({d:.1%})")

    # Paused time (logged since Nov 30, 2026 as "Resumed after N s.") is not dead air.
    resumes = [(when(r), float(m.group(1))) for r in rows if not r["artist"]
               for m in [re.match(r"Resumed after (\d+) s", r["note"])] if m]
    paused_total = sum(s for _, s in resumes)
    dead = []
    for a, b in zip(plays, plays[1:]):
        paused = sum(s for t, s in resumes if when(a) <= t <= when(b))
        played = (when(b) - when(a)).total_seconds() - paused
        length = float(a["duration"] or 0)
        if b["how"] == "auto" and length and played > length + 2:
            dead.append(f'{a["title"]}: next song started {played - length:.0f} s after the end')

    minutes = (when(rows[-1]) - when(rows[0])).total_seconds() / 60
    styles = {}
    for r in plays[1:]:
        styles[r["style"]] = styles.get(r["style"], 0) + 1
    print(f"{len(plays)} songs over {minutes:.0f} minutes. Styles: {styles}. "
          f"Pairs played: {sum(r['pair'] == 'yes' for r in plays)}.")
    print(f"Skips: {sum(r['how'] == 'skip' for r in plays)}. Notes: {len(notes)}. "
          f"Paused: {paused_total / 60:.0f} min.")
    for n in notes:
        print("  note:", n)
    for c in feel_closest:
        print("  nothing felt close, closest feel used:", c)
    for p in problems + dead:
        print("  PROBLEM:", p)
    print("Every rule followed." if not problems and not dead else f"{len(problems) + len(dead)} problems.")


if __name__ == "__main__":
    main(sys.argv[1])
