"""Saves recovery, training-load and progress data from Garmin as JSON in data/health/.

Called by export_data.py during the daily sync. Every call is optional: if Garmin does not
have a metric for your watch, that file is simply skipped.
"""
import json
import time
from datetime import date, timedelta
from pathlib import Path

OUT = Path("data/health")
START = date(2024, 1, 1)  # all history since January 2024
MAX_NEW = 400  # per-day lookups fetched per run, so the first backfill spreads over a few days


def _save(name, data):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(data, default=str))


def _load(name):
    try:
        data = json.loads((OUT / f"{name}.json").read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _by_day(name, fetch, days, refresh, slim=lambda x: x):
    """Keeps every day already saved, fetches the missing ones (MAX_NEW per run) and the last `refresh` days again."""
    saved, today, new = _load(name), date.today(), 0
    for d in sorted(set(days), reverse=True):
        key = d.isoformat()
        if key in saved and (today - d).days > refresh:
            continue
        if new >= MAX_NEW:
            break
        try:
            saved[key] = slim(fetch(key))
        except Exception as e:  # noqa: BLE001
            print(f"{name} {key}: skipped ({type(e).__name__})")
            continue
        new += 1
        time.sleep(0.3)
    missing = sum(1 for d in set(days) if d.isoformat() not in saved)
    print(f"{name}: {new} fetched, {len(saved)} saved, {missing} still to fetch")
    return {k: slim(v) for k, v in sorted(saved.items())}


READINESS_KEYS = ("calendarDate", "level", "score", "feedbackShort", "sleepScore", "recoveryTime", "acuteLoad", "hrvWeeklyAverage")


def _readiness(r):
    if isinstance(r, list):
        r = r[0] if r else {}
    return {k: r.get(k) for k in READINESS_KEYS} if isinstance(r, dict) else {}


def _slim_sleep(rows):
    # drop clock times and empty values so the file stays small enough for the phone widget
    for row in rows:
        v = row.get("values") if isinstance(row, dict) else None
        if isinstance(v, dict):
            row["values"] = {k: x for k, x in v.items() if x is not None and not k.endswith("InMillis")}
    return rows


def _chunks(start, end, days):
    cur = start
    while cur <= end:
        nxt = min(cur + timedelta(days=days - 1), end)
        yield cur.isoformat(), nxt.isoformat()
        cur = nxt + timedelta(days=1)


def _try(label, fn):
    try:
        out = fn()
        print(f"{label}: ok")
        return out
    except Exception as e:  # noqa: BLE001
        print(f"{label}: skipped ({type(e).__name__}: {e})")
        return None


def run(client, acts=None):
    today = date.today()

    def ranged(method, days=28, start=START):
        rows = []
        for a, b in _chunks(start, today, days):
            r = method(a, b)
            if isinstance(r, list):
                rows += r
            elif r is not None:
                rows.append(r)
        return rows

    for name, method, days in [
        ("resting_hr", client.get_rhr_daily, 90),
        ("sleep", client.get_sleep_daily, 28),
        ("body_battery", client.get_daily_body_battery_stats, 28),
        ("stress", client.get_daily_stress_stats, 28),
        ("hrv", client.get_hrv_data_range, 28),
        ("steps", client.get_daily_steps, 28),
    ]:
        data = _try(name, lambda m=method, d=days: ranged(m, d))
        if data is not None:
            _save(name, _slim_sleep(data) if name == "sleep" else data)

    rp = _try("race_predictions", lambda: [client.get_race_predictions(a, b, "monthly") for a, b in _chunks(START, today, 360)])
    if rp is not None:
        _save("race_predictions", rp)
    es = _try("endurance_score", lambda: [client.get_endurance_score(a, b, "weekly") for a, b in _chunks(START, today, 360)])
    if es is not None:
        _save("endurance_score", es)

    # training status: once a week since January 2024 (the same days each run), plus today
    weekly = [START + timedelta(days=7 * k) for k in range((today - START).days // 7 + 1)] + [today]
    ts = _try("training_status", lambda: _by_day("training_status", client.get_daily_training_status, weekly, refresh=0))
    if ts is not None:
        _save("training_status", ts)

    # training readiness: every day since January 2024 (older watches have none: saved empty)
    daily = [today - timedelta(days=k) for k in range((today - START).days + 1)]
    rd = _try("readiness", lambda: _by_day("readiness", client.get_morning_training_readiness, daily, refresh=2, slim=_readiness))
    if rd is not None:
        _save("readiness", rd)

    # strength sets logged on the watch, last 60 days
    if acts is not None and "activity_id" in acts.columns:
        recent = acts[(acts.type == "strength_training") & (acts.date >= str(today - timedelta(days=60)))]
        sets = _try("strength_sets", lambda: {str(int(i)): client.get_activity_exercise_sets(int(i)) for i in recent.activity_id.dropna()})
        if sets is not None:
            _save("strength_sets", sets)
