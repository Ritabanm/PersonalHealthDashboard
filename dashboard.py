#!/usr/bin/env python3
"""
Personal Apple Health Dashboard Backend (FastAPI)
-------------------------------------------------
Run:
  python3 dashboard.py
Then open http://127.0.0.1:8765
"""

import json
import math
import os
import re
import sqlite3
import tempfile
import threading
import urllib.request
import uuid
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from convert_export import DATA_DIR, DB_PATH, convert_export, init_db

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

app = FastAPI(title="Personal Health Dashboard")

# Track background import jobs
IMPORT_JOBS: dict[str, dict] = {}

METRIC_META = {
    "steps": {"label": "Steps", "unit": "steps", "agg": "AVG", "sum_meaningful": True, "color": "#ff9f0a"},
    "active_energy_cal": {"label": "Active Calories", "unit": "kcal", "agg": "AVG", "sum_meaningful": True, "color": "#ff375f"},
    "basal_energy_cal": {"label": "Resting Calories", "unit": "kcal", "agg": "AVG", "sum_meaningful": True, "color": "#ff6482"},
    "distance_mi": {"label": "Walking/Running Distance", "unit": "mi", "agg": "AVG", "sum_meaningful": True, "color": "#30d158"},
    "exercise_min": {"label": "Exercise Minutes", "unit": "min", "agg": "AVG", "sum_meaningful": True, "color": "#32d74b"},
    "stand_hours": {"label": "Stand Hours", "unit": "hrs", "agg": "AVG", "sum_meaningful": False, "color": "#64d2ff"},
    "sleep_total_min": {"label": "Total Sleep", "unit": "hrs", "scale": 1 / 60.0, "agg": "AVG", "sum_meaningful": False, "color": "#5e5ce6"},
    "sleep_deep_min": {"label": "Deep Sleep", "unit": "min", "agg": "AVG", "sum_meaningful": False, "color": "#4b48c8"},
    "sleep_rem_min": {"label": "REM Sleep", "unit": "min", "agg": "AVG", "sum_meaningful": False, "color": "#64d2ff"},
    "sleep_core_min": {"label": "Core Sleep", "unit": "min", "agg": "AVG", "sum_meaningful": False, "color": "#7d7aff"},
    "resting_hr": {"label": "Resting Heart Rate", "unit": "bpm", "agg": "AVG", "sum_meaningful": False, "color": "#ff2d55"},
    "hr_avg": {"label": "Average Heart Rate", "unit": "bpm", "agg": "AVG", "sum_meaningful": False, "color": "#ff453a"},
    "walking_hr": {"label": "Walking Heart Rate", "unit": "bpm", "agg": "AVG", "sum_meaningful": False, "color": "#ff6961"},
    "hrv_ms": {"label": "Heart Rate Variability (HRV)", "unit": "ms", "agg": "AVG", "sum_meaningful": False, "color": "#bf5af2"},
    "respiratory_rate": {"label": "Respiratory Rate", "unit": "br/min", "agg": "AVG", "sum_meaningful": False, "color": "#5ac8fa"},
    "vo2_max": {"label": "Cardio Fitness (VO2 Max)", "unit": "mL/kg·min", "agg": "AVG", "sum_meaningful": False, "color": "#30d158"},
    "daylight_min": {"label": "Time in Daylight", "unit": "min", "agg": "AVG", "sum_meaningful": True, "color": "#ffd60a"},
    "flights_climbed": {"label": "Flights Climbed", "unit": "flights", "agg": "AVG", "sum_meaningful": True, "color": "#ff9f0a"},
    "walking_speed_mph": {"label": "Walking Speed", "unit": "mph", "agg": "AVG", "sum_meaningful": False, "color": "#64d2ff"},
    "env_audio_db": {"label": "Environmental Audio", "unit": "dB", "agg": "AVG", "sum_meaningful": False, "color": "#ac8e68"},
    "headphone_audio_db": {"label": "Headphone Audio", "unit": "dB", "agg": "AVG", "sum_meaningful": False, "color": "#ffd60a"},
    "workout_duration_min": {"label": "Workout Duration", "unit": "min", "agg": "SUM", "sum_meaningful": True, "color": "#30d158"},
    "workout_calories": {"label": "Workout Calories", "unit": "kcal", "agg": "SUM", "sum_meaningful": True, "color": "#ff375f"},
}

DOW_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def get_db() -> sqlite3.Connection:
    if not DB_PATH.exists():
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(DB_PATH)
        init_db(conn)
    else:
        conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def year_clause(year: Optional[str]) -> tuple[str, list]:
    if year and year != "all":
        try:
            return "WHERE year = ?", [int(year)]
        except ValueError:
            pass
    return "", []


def pct_delta(cur, prev):
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / abs(prev) * 100.0, 1)


def pearson_r(xs: list[float], ys: list[float]) -> Optional[float]:
    n = len(xs)
    if n < 5:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return round(num / (dx * dy), 3)


@app.get("/", response_class=HTMLResponse)
def index():
    html_file = STATIC_DIR / "index.html"
    if not html_file.exists():
        return HTMLResponse("<h1>Dashboard UI not found</h1>", status_code=404)
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/api/overview")
def api_overview(year: str = Query("all")):
    conn = get_db()
    years = [r[0] for r in conn.execute("SELECT DISTINCT year FROM daily_metrics ORDER BY year DESC").fetchall()]
    imports = [dict(r) for r in conn.execute("SELECT * FROM imports ORDER BY id DESC LIMIT 10").fetchall()]

    where, params = year_clause(year)
    row = conn.execute(f"""
        SELECT
            COUNT(*) as days,
            MIN(date) as date_min,
            MAX(date) as date_max,
            ROUND(AVG(steps), 0) as avg_steps,
            ROUND(SUM(steps), 0) as total_steps,
            ROUND(AVG(active_energy_cal), 0) as avg_active_cal,
            ROUND(AVG(exercise_min), 1) as avg_exercise_min,
            ROUND(AVG(sleep_total_min) / 60.0, 2) as avg_sleep_hr,
            ROUND(AVG(resting_hr), 1) as avg_resting_hr,
            ROUND(AVG(hrv_ms), 1) as avg_hrv_ms,
            ROUND(AVG(distance_mi), 2) as avg_distance_mi,
            ROUND(SUM(distance_mi), 1) as total_distance_mi,
            ROUND(AVG(vo2_max), 1) as avg_vo2_max,
            SUM(workout_count) as total_workouts,
            ROUND(SUM(workout_duration_min) / 60.0, 1) as total_workout_hrs,
            SUM(CASE WHEN active_energy_goal > 0 AND active_energy_cal >= active_energy_goal THEN 1 ELSE 0 END) as move_closed,
            SUM(CASE WHEN active_energy_goal > 0 THEN 1 ELSE 0 END) as move_tracked,
            SUM(CASE WHEN exercise_goal > 0 AND exercise_min >= exercise_goal THEN 1 ELSE 0 END) as ex_closed,
            SUM(CASE WHEN exercise_goal > 0 THEN 1 ELSE 0 END) as ex_tracked,
            SUM(CASE WHEN stand_hours_goal > 0 AND stand_hours >= stand_hours_goal THEN 1 ELSE 0 END) as stand_closed,
            SUM(CASE WHEN stand_hours_goal > 0 THEN 1 ELSE 0 END) as stand_tracked
        FROM daily_metrics {where}
    """, params).fetchone()

    kpis = dict(row) if row else {}

    # Compute YoY delta when a specific year is selected and previous year exists
    deltas = {}
    if year != "all":
        try:
            prev_y = int(year) - 1
            if prev_y in years:
                prow = conn.execute("""
                    SELECT
                        ROUND(AVG(steps), 0) as avg_steps,
                        ROUND(AVG(active_energy_cal), 0) as avg_active_cal,
                        ROUND(AVG(exercise_min), 1) as avg_exercise_min,
                        ROUND(AVG(sleep_total_min) / 60.0, 2) as avg_sleep_hr,
                        ROUND(AVG(resting_hr), 1) as avg_resting_hr,
                        ROUND(AVG(hrv_ms), 1) as avg_hrv_ms,
                        SUM(workout_count) as total_workouts
                    FROM daily_metrics WHERE year = ?
                """, [prev_y]).fetchone()
                if prow:
                    p = dict(prow)
                    for k in ("avg_steps", "avg_active_cal", "avg_exercise_min", "avg_sleep_hr", "avg_resting_hr", "avg_hrv_ms", "total_workouts"):
                        deltas[k] = pct_delta(kpis.get(k), p.get(k))
        except ValueError:
            pass

    conn.close()
    return {
        "years": years,
        "selected_year": year,
        "kpis": kpis,
        "deltas": deltas,
        "imports": imports,
        "metrics": METRIC_META,
    }


@app.get("/api/timeseries")
def api_timeseries(
    metric: str = Query("steps"),
    year: str = Query("all"),
    granularity: str = Query("month"),
):
    if metric not in METRIC_META:
        raise HTTPException(400, f"Unknown metric: {metric}")
    meta = METRIC_META[metric]
    scale = meta.get("scale", 1.0)
    where, params = year_clause(year)
    conn = get_db()

    if granularity == "day":
        rows = conn.execute(
            f"SELECT date as label, {metric} as val FROM daily_metrics {where} ORDER BY date ASC",
            params,
        ).fetchall()
        labels = [r["label"] for r in rows]
        values = [round(r["val"] * scale, 2) if r["val"] is not None else None for r in rows]
        # 7-day rolling average
        rolling = []
        for i in range(len(values)):
            window = [v for v in values[max(0, i - 6):i + 1] if v is not None]
            rolling.append(round(sum(window) / len(window), 2) if window else None)
    elif granularity == "week":
        rows = conn.execute(
            f"""
            SELECT strftime('%Y-W%W', date) as label,
                   AVG({metric}) as val
            FROM daily_metrics {where}
            GROUP BY label ORDER BY label ASC
            """,
            params,
        ).fetchall()
        labels = [r["label"] for r in rows]
        values = [round(r["val"] * scale, 2) if r["val"] is not None else None for r in rows]
        rolling = None
    else:  # month
        agg_fn = "SUM" if metric in ("workout_duration_min", "workout_calories") else "AVG"
        rows = conn.execute(
            f"""
            SELECT month as label, {agg_fn}({metric}) as val
            FROM daily_metrics {where}
            GROUP BY month ORDER BY month ASC
            """,
            params,
        ).fetchall()
        labels = [r["label"] for r in rows]
        values = [round(r["val"] * scale, 2) if r["val"] is not None else None for r in rows]
        rolling = None

    conn.close()
    return {
        "metric": metric,
        "meta": meta,
        "granularity": granularity,
        "labels": labels,
        "values": values,
        "rolling7": rolling,
    }


@app.get("/api/yearly-breakdown")
def api_yearly_breakdown():
    conn = get_db()
    rows = conn.execute("""
        SELECT
            year,
            COUNT(*) as days,
            MIN(date) as first_date,
            MAX(date) as last_date,
            ROUND(AVG(steps), 0) as avg_steps,
            ROUND(SUM(steps), 0) as total_steps,
            ROUND(SUM(distance_mi), 1) as total_distance_mi,
            ROUND(AVG(active_energy_cal), 0) as avg_active_cal,
            ROUND(AVG(exercise_min), 1) as avg_exercise_min,
            ROUND(AVG(sleep_total_min) / 60.0, 2) as avg_sleep_hr,
            ROUND(AVG(sleep_deep_min), 0) as avg_deep_min,
            ROUND(AVG(sleep_rem_min), 0) as avg_rem_min,
            ROUND(AVG(resting_hr), 1) as avg_resting_hr,
            ROUND(AVG(hrv_ms), 1) as avg_hrv_ms,
            ROUND(AVG(vo2_max), 1) as avg_vo2_max,
            ROUND(AVG(daylight_min), 0) as avg_daylight_min,
            SUM(workout_count) as total_workouts,
            ROUND(SUM(workout_duration_min) / 60.0, 1) as total_workout_hrs,
            ROUND(SUM(workout_calories), 0) as total_workout_cal,
            ROUND(100.0 * SUM(CASE WHEN active_energy_goal > 0 AND active_energy_cal >= active_energy_goal THEN 1 ELSE 0 END)
                  / NULLIF(SUM(CASE WHEN active_energy_goal > 0 THEN 1 ELSE 0 END), 0), 1) as move_ring_pct
        FROM daily_metrics
        GROUP BY year
        ORDER BY year ASC
    """).fetchall()
    conn.close()
    return {"years": [dict(r) for r in rows]}


@app.get("/api/sleep")
def api_sleep(year: str = Query("all"), granularity: str = Query("month")):
    where, params = year_clause(year)
    conn = get_db()
    grp = "month" if granularity == "month" else ("strftime('%Y-W%W', date)" if granularity == "week" else "date")
    rows = conn.execute(f"""
        SELECT
            {grp} as label,
            ROUND(AVG(sleep_total_min) / 60.0, 2) as total_hr,
            ROUND(AVG(sleep_deep_min) / 60.0, 2) as deep_hr,
            ROUND(AVG(sleep_core_min) / 60.0, 2) as core_hr,
            ROUND(AVG(sleep_rem_min) / 60.0, 2) as rem_hr,
            ROUND(AVG(sleep_awake_min) / 60.0, 2) as awake_hr
        FROM daily_metrics
        {where}
        {"AND" if where else "WHERE"} sleep_total_min IS NOT NULL
        GROUP BY label
        ORDER BY label ASC
    """, params).fetchall()

    summary = conn.execute(f"""
        SELECT
            COUNT(*) as nights,
            ROUND(AVG(sleep_total_min) / 60.0, 2) as avg_total_hr,
            ROUND(AVG(sleep_deep_min), 0) as avg_deep_min,
            ROUND(AVG(sleep_core_min), 0) as avg_core_min,
            ROUND(AVG(sleep_rem_min), 0) as avg_rem_min,
            ROUND(AVG(sleep_awake_min), 0) as avg_awake_min,
            ROUND(100.0 * SUM(CASE WHEN sleep_total_min >= 420 THEN 1 ELSE 0 END) / NULLIF(COUNT(*), 0), 1) as pct_7h_plus
        FROM daily_metrics
        {where}
        {"AND" if where else "WHERE"} sleep_total_min IS NOT NULL
    """, params).fetchone()
    conn.close()
    return {
        "summary": dict(summary) if summary else {},
        "series": [dict(r) for r in rows],
    }


@app.get("/api/workouts")
def api_workouts(year: str = Query("all")):
    where, params = year_clause(year)
    conn = get_db()

    by_month = [dict(r) for r in conn.execute(f"""
        SELECT month, COUNT(*) as count,
               ROUND(SUM(duration_min), 0) as total_min,
               ROUND(SUM(active_energy_cal), 0) as total_cal,
               ROUND(AVG(hr_avg), 1) as avg_hr
        FROM workouts {where}
        GROUP BY month ORDER BY month ASC
    """, params).fetchall()]

    by_type = [dict(r) for r in conn.execute(f"""
        SELECT workout_type, COUNT(*) as count,
               ROUND(SUM(duration_min), 0) as total_min,
               ROUND(AVG(duration_min), 1) as avg_min,
               ROUND(SUM(active_energy_cal), 0) as total_cal,
               ROUND(AVG(hr_avg), 1) as avg_hr
        FROM workouts {where}
        GROUP BY workout_type ORDER BY count DESC
    """, params).fetchall()]

    recent = [dict(r) for r in conn.execute(f"""
        SELECT date, start_time, workout_type,
               ROUND(duration_min, 1) as duration_min,
               ROUND(active_energy_cal, 0) as active_energy_cal,
               ROUND(hr_avg, 0) as hr_avg,
               ROUND(hr_max, 0) as hr_max
        FROM workouts {where}
        ORDER BY start_time DESC LIMIT 100
    """, params).fetchall()]

    conn.close()
    return {"by_month": by_month, "by_type": by_type, "recent": recent}


@app.get("/api/rings")
def api_rings(year: str = Query("all")):
    where, params = year_clause(year)
    conn = get_db()
    rows = [dict(r) for r in conn.execute(f"""
        SELECT date, active_energy_cal, active_energy_goal,
               exercise_min, exercise_goal, stand_hours, stand_hours_goal
        FROM daily_metrics
        {where}
        {"AND" if where else "WHERE"} active_energy_goal > 0
        ORDER BY date ASC
    """, params).fetchall()]
    conn.close()

    # Compute longest all-3-rings streak
    best_streak = 0
    cur_streak = 0
    all_closed = 0
    for r in rows:
        m = (r["active_energy_cal"] or 0) >= (r["active_energy_goal"] or 999999)
        e = (r["exercise_min"] or 0) >= (r["exercise_goal"] or 999999)
        s = (r["stand_hours"] or 0) >= (r["stand_hours_goal"] or 999999)
        if m and e and s:
            all_closed += 1
            cur_streak += 1
            if cur_streak > best_streak:
                best_streak = cur_streak
        else:
            cur_streak = 0

    return {
        "days": rows[-366:],  # last 366 days for calendar view
        "total_tracked": len(rows),
        "all_three_closed": all_closed,
        "best_streak": best_streak,
    }


@app.get("/api/insights")
def api_insights(year: str = Query("all")):
    where, params = year_clause(year)
    conn = get_db()

    # Day of week pattern
    dow_rows = conn.execute(f"""
        SELECT day_of_week,
               ROUND(AVG(steps), 0) as avg_steps,
               ROUND(AVG(active_energy_cal), 0) as avg_cal,
               ROUND(AVG(sleep_total_min)/60.0, 2) as avg_sleep_hr,
               SUM(workout_count) as workouts
        FROM daily_metrics {where}
        GROUP BY day_of_week ORDER BY day_of_week ASC
    """, params).fetchall()
    by_dow = [
        {"day": DOW_NAMES[r["day_of_week"]], **dict(r)}
        for r in dow_rows
    ]

    # Workout days vs rest days
    wvr = conn.execute(f"""
        SELECT
            CASE WHEN workout_count > 0 THEN 'Workout Day' ELSE 'Rest Day' END as kind,
            COUNT(*) as days,
            ROUND(AVG(steps), 0) as avg_steps,
            ROUND(AVG(active_energy_cal), 0) as avg_cal,
            ROUND(AVG(sleep_total_min)/60.0, 2) as avg_sleep_hr,
            ROUND(AVG(hrv_ms), 1) as avg_hrv,
            ROUND(AVG(resting_hr), 1) as avg_rhr
        FROM daily_metrics {where}
        GROUP BY kind
    """, params).fetchall()

    # Sleep vs HRV correlation
    corr_rows = conn.execute(f"""
        SELECT sleep_total_min/60.0 as sleep_hr, hrv_ms, resting_hr, steps
        FROM daily_metrics {where}
    """, params).fetchall()

    sleep_hrv_pairs = [(r["sleep_hr"], r["hrv_ms"]) for r in corr_rows if r["sleep_hr"] and r["hrv_ms"]]
    steps_rhr_pairs = [(r["steps"], r["resting_hr"]) for r in corr_rows if r["steps"] and r["resting_hr"]]

    conn.close()
    return {
        "by_dow": by_dow,
        "workout_vs_rest": [dict(r) for r in wvr],
        "correlations": {
            "sleep_vs_hrv": pearson_r([p[0] for p in sleep_hrv_pairs], [p[1] for p in sleep_hrv_pairs]),
            "steps_vs_rhr": pearson_r([p[0] for p in steps_rhr_pairs], [p[1] for p in steps_rhr_pairs]),
        },
    }


# ---------------------------------------------------------------------------
# Smart Local Health Q&A Engine (+ optional Gemini/OpenAI LLM mode)
# ---------------------------------------------------------------------------

class ChatRequest(BaseModel):
    question: str
    year: str = "all"
    llm_provider: Optional[str] = None  # "gemini" or "openai"
    api_key: Optional[str] = None


METRIC_KEYWORDS = [
    ("sleep_deep_min", ["deep sleep"]),
    ("sleep_rem_min", ["rem sleep", "rem"]),
    ("sleep_core_min", ["core sleep"]),
    ("sleep_total_min", ["sleep", "slept", "asleep", "bed"]),
    ("resting_hr", ["resting heart rate", "resting hr", "rhr"]),
    ("walking_hr", ["walking heart rate", "walking hr"]),
    ("hrv_ms", ["hrv", "heart rate variability", "variability"]),
    ("hr_avg", ["heart rate", "bpm", "pulse", "hr"]),
    ("steps", ["step", "steps", "walked"]),
    ("active_energy_cal", ["active calorie", "calories burned", "active energy", "move ring", "calorie", "burn"]),
    ("exercise_min", ["exercise", "exercise ring", "active minutes"]),
    ("stand_hours", ["stand", "standing"]),
    ("distance_mi", ["distance", "miles", "ran", "running distance"]),
    ("vo2_max", ["vo2", "cardio fitness"]),
    ("respiratory_rate", ["respiratory", "breathing"]),
    ("daylight_min", ["daylight", "sunlight", "outside", "sun"]),
    ("flights_climbed", ["flight", "stairs", "climbed"]),
    ("walking_speed_mph", ["walking speed", "pace"]),
    ("headphone_audio_db", ["headphone", "audio"]),
    ("env_audio_db", ["noise", "environmental audio", "decibel"]),
    ("workout_duration_min", ["workout duration", "workout time"]),
]


def detect_metrics(q: str) -> list[str]:
    ql = q.lower()
    found = []
    for col, kws in METRIC_KEYWORDS:
        if any(kw in ql for kw in kws):
            if col not in found:
                found.append(col)
    return found


def detect_years(q: str, available_years: list[int]) -> list[int]:
    ys = [int(y) for y in re.findall(r"\b(20\d{2})\b", q)]
    ys = [y for y in ys if y in available_years]
    if "this year" in q.lower() and available_years:
        if available_years[0] not in ys:
            ys.append(available_years[0])
    if "last year" in q.lower() and len(available_years) >= 2:
        if available_years[1] not in ys:
            ys.append(available_years[1])
    return sorted(set(ys))


def fmt_val(col: str, val) -> str:
    if val is None:
        return "N/A"
    meta = METRIC_META[col]
    v = val * meta.get("scale", 1.0)
    if col in ("steps", "active_energy_cal", "basal_energy_cal", "workout_calories"):
        return f"{v:,.0f} {meta['unit']}"
    return f"{v:,.1f} {meta['unit']}"


def answer_locally(question: str, selected_year: str) -> dict:
    conn = get_db()
    available_years = [r[0] for r in conn.execute("SELECT DISTINCT year FROM daily_metrics ORDER BY year DESC").fetchall()]
    if not available_years:
        conn.close()
        return {"answer": "No health data loaded yet. Import an `export.xml` first!", "suggestions": []}

    ql = question.lower().strip()
    mentioned_years = detect_years(question, available_years)
    metrics = detect_metrics(question)
    is_workout_q = any(w in ql for w in ["workout", "gym", "strength", "training", "lift", "lifting", "run", "running", "cardio"])

    # Determine scope years
    if mentioned_years:
        scope_years = mentioned_years
    elif selected_year != "all":
        scope_years = [int(selected_year)]
    else:
        scope_years = sorted(available_years)

    year_label = ", ".join(str(y) for y in scope_years) if len(scope_years) < len(available_years) else "All Time"
    placeholders = ",".join("?" * len(scope_years))

    # 1. Yearly breakdown / full summary
    if any(k in ql for k in ["yearly breakdown", "year by year", "all years", "summary", "overview", "recap"]):
        rows = conn.execute("""
            SELECT year, COUNT(*) as days, ROUND(AVG(steps),0) as steps,
                   ROUND(AVG(active_energy_cal),0) as cal,
                   ROUND(AVG(sleep_total_min)/60.0,2) as sleep,
                   ROUND(AVG(resting_hr),1) as rhr,
                   ROUND(AVG(hrv_ms),1) as hrv,
                   SUM(workout_count) as workouts
            FROM daily_metrics GROUP BY year ORDER BY year ASC
        """).fetchall()
        lines = ["Here is your **year-by-year health breakdown**:\n"]
        table = {
            "headers": ["Year", "Days", "Avg Steps", "Avg Active Cal", "Avg Sleep", "Resting HR", "Avg HRV", "Workouts"],
            "rows": [
                [str(r["year"]), str(r["days"]), f"{int(r['steps'] or 0):,}", f"{int(r['cal'] or 0):,} kcal",
                 f"{r['sleep']} hrs", f"{r['rhr']} bpm", f"{r['hrv']} ms", str(r["workouts"] or 0)]
                for r in rows
            ],
        }
        if len(rows) >= 2:
            first, last = rows[0], rows[-1]
            lines.append(
                f"- From **{first['year']}** to **{last['year']}**, your workouts went from **{first['workouts']}** to **{last['workouts']}**, "
                f"average sleep went from **{first['sleep']}h** to **{last['sleep']}h**, and HRV moved from **{first['hrv']} ms** to **{last['hrv']} ms**."
            )
        conn.close()
        return {
            "answer": "\n".join(lines),
            "table": table,
            "suggestions": [
                "Compare my 2025 vs 2026 health stats",
                "How do workout days compare to rest days?",
                "What was my best month for workouts?",
            ],
        }

    # 2. Workout days vs rest days / correlation
    if any(k in ql for k in ["workout day", "rest day", "correlat", "impact", "affect", "relationship"]):
        if "workout" in ql or "rest" in ql:
            rows = conn.execute(f"""
                SELECT CASE WHEN workout_count > 0 THEN 'Workout Days' ELSE 'Rest Days' END as grp,
                       COUNT(*) as days, ROUND(AVG(steps),0) as steps,
                       ROUND(AVG(active_energy_cal),0) as cal,
                       ROUND(AVG(sleep_total_min)/60.0,2) as sleep,
                       ROUND(AVG(hrv_ms),1) as hrv, ROUND(AVG(resting_hr),1) as rhr
                FROM daily_metrics WHERE year IN ({placeholders}) GROUP BY grp
            """, scope_years).fetchall()
            table = {
                "headers": ["Day Type", "Days", "Avg Steps", "Avg Active Cal", "Avg Sleep", "Avg HRV", "Resting HR"],
                "rows": [
                    [r["grp"], str(r["days"]), f"{int(r['steps'] or 0):,}", f"{int(r['cal'] or 0):,} kcal",
                     f"{r['sleep']} hrs", f"{r['hrv']} ms", f"{r['rhr']} bpm"]
                    for r in rows
                ],
            }
            conn.close()
            return {
                "answer": f"Here is how your **Workout Days vs. Rest Days** compare ({year_label}):",
                "table": table,
                "suggestions": ["Which day of the week am I most active?", "What is the correlation between sleep and HRV?"],
            }
        else:
            # Correlations
            rows = conn.execute(f"SELECT sleep_total_min/60.0 as sl, hrv_ms, resting_hr, steps, active_energy_cal FROM daily_metrics WHERE year IN ({placeholders})", scope_years).fetchall()
            r_sl_hrv = pearson_r([r["sl"] for r in rows if r["sl"] and r["hrv_ms"]], [r["hrv_ms"] for r in rows if r["sl"] and r["hrv_ms"]])
            r_st_rhr = pearson_r([r["steps"] for r in rows if r["steps"] and r["resting_hr"]], [r["resting_hr"] for r in rows if r["steps"] and r["resting_hr"]])
            r_sl_st = pearson_r([r["sl"] for r in rows if r["sl"] and r["steps"]], [r["steps"] for r in rows if r["sl"] and r["steps"]])
            conn.close()
            return {
                "answer": (
                    f"Key daily correlations across **{year_label}** (Pearson *r*):\n"
                    f"- **Sleep Duration vs. HRV:** `r = {r_sl_hrv}`\n"
                    f"- **Daily Steps vs. Resting HR:** `r = {r_st_rhr}`\n"
                    f"- **Sleep Duration vs. Steps:** `r = {r_sl_st}`\n\n"
                    f"*(Values near +1 or -1 indicate strong linear correlation; values near 0 mean day-to-day noise dominates and multi-week trends matter more.)*"
                ),
                "suggestions": ["How has my HRV trended over time?", "Show my workout days vs rest days"],
            }

    # 3. Day of week pattern
    if any(k in ql for k in ["day of the week", "day of week", "which day", "weekday", "weekend", "monday", "sunday"]):
        rows = conn.execute(f"""
            SELECT day_of_week, ROUND(AVG(steps),0) as steps,
                   ROUND(AVG(active_energy_cal),0) as cal,
                   ROUND(AVG(sleep_total_min)/60.0,2) as sleep,
                   SUM(workout_count) as workouts
            FROM daily_metrics WHERE year IN ({placeholders})
            GROUP BY day_of_week ORDER BY day_of_week ASC
        """, scope_years).fetchall()
        best_steps = max(rows, key=lambda r: r["steps"] or 0)
        best_wo = max(rows, key=lambda r: r["workouts"] or 0)
        best_sleep = max(rows, key=lambda r: r["sleep"] or 0)
        table = {
            "headers": ["Day", "Avg Steps", "Avg Active Cal", "Avg Sleep", "Workouts"],
            "rows": [
                [DOW_NAMES[r["day_of_week"]], f"{int(r['steps'] or 0):,}", f"{int(r['cal'] or 0):,} kcal",
                 f"{r['sleep']} hrs", str(r["workouts"] or 0)]
                for r in rows
            ],
        }
        conn.close()
        return {
            "answer": (
                f"Your **day-of-week patterns** ({year_label}):\n"
                f"- Most steps: **{DOW_NAMES[best_steps['day_of_week']]}** ({int(best_steps['steps']):,} avg steps)\n"
                f"- Most workouts: **{DOW_NAMES[best_wo['day_of_week']]}** ({best_wo['workouts']} workouts)\n"
                f"- Most sleep: **{DOW_NAMES[best_sleep['day_of_week']]}** ({best_sleep['sleep']} hrs avg)"
            ),
            "table": table,
            "suggestions": ["Show my top 10 highest step days", "Give me a yearly breakdown"],
        }

    # 4. Compare years (e.g. "compare 2025 vs 2026")
    if ("compare" in ql or " vs " in ql or "difference" in ql) and (len(mentioned_years) >= 2 or len(available_years) >= 2):
        cmp_years = mentioned_years if len(mentioned_years) >= 2 else sorted(available_years[-2:] if len(available_years) >= 2 else available_years)
        # Actually available_years is DESC, so take the two most recent if not specified
        if len(mentioned_years) < 2:
            cmp_years = sorted(available_years[:2])
        y1, y2 = cmp_years[0], cmp_years[-1]
        cols_to_cmp = metrics if metrics else ["steps", "active_energy_cal", "sleep_total_min", "resting_hr", "hrv_ms"]
        rows_out = []
        for col in cols_to_cmp:
            v1 = conn.execute(f"SELECT AVG({col}) FROM daily_metrics WHERE year = ?", [y1]).fetchone()[0]
            v2 = conn.execute(f"SELECT AVG({col}) FROM daily_metrics WHERE year = ?", [y2]).fetchone()[0]
            d = pct_delta(v2, v1)
            d_str = f"{'+' if d and d > 0 else ''}{d}%" if d is not None else "—"
            rows_out.append([METRIC_META[col]["label"], fmt_val(col, v1), fmt_val(col, v2), d_str])
        # Also include workouts
        w1 = conn.execute("SELECT COUNT(*) FROM workouts WHERE year = ?", [y1]).fetchone()[0]
        w2 = conn.execute("SELECT COUNT(*) FROM workouts WHERE year = ?", [y2]).fetchone()[0]
        dw = pct_delta(w2, w1)
        rows_out.append(["Workouts", str(w1), str(w2), f"{'+' if dw and dw > 0 else ''}{dw}%" if dw is not None else "—"])
        conn.close()
        return {
            "answer": f"Here is your **{y1} vs. {y2}** comparison:",
            "table": {"headers": ["Metric", str(y1), str(y2), "Change"], "rows": rows_out},
            "suggestions": [f"What was my best month in {y2}?", "Show my workout breakdown"],
        }

    # 5. Workouts specific questions
    if is_workout_q and not any(m in metrics for m in ("steps", "sleep_total_min", "hrv_ms", "resting_hr")):
        if any(k in ql for k in ["best month", "most active month", "top month", "month"]):
            rows = conn.execute(f"""
                SELECT month, COUNT(*) as cnt, ROUND(SUM(duration_min),0) as mins,
                       ROUND(SUM(active_energy_cal),0) as cal, ROUND(AVG(hr_avg),0) as hr
                FROM workouts WHERE year IN ({placeholders})
                GROUP BY month ORDER BY cnt DESC LIMIT 6
            """, scope_years).fetchall()
            top = rows[0] if rows else None
            conn.close()
            if not top:
                return {"answer": f"No workouts recorded for {year_label}.", "suggestions": []}
            return {
                "answer": f"Your best workout month ({year_label}) was **{top['month']}** with **{top['cnt']} workouts** ({int(top['mins'] or 0):,} min, {int(top['cal'] or 0):,} kcal burned)!",
                "table": {
                    "headers": ["Month", "Workouts", "Total Min", "Calories", "Avg HR"],
                    "rows": [[r["month"], str(r["cnt"]), f"{int(r['mins'] or 0):,}", f"{int(r['cal'] or 0):,}", f"{int(r['hr'] or 0)} bpm"] for r in rows],
                },
                "suggestions": ["How do workout days compare to rest days?", "Compare 2025 vs 2026"],
            }
        else:
            rows = conn.execute(f"""
                SELECT workout_type, COUNT(*) as cnt, ROUND(AVG(duration_min),1) as avg_min,
                       ROUND(SUM(duration_min)/60.0,1) as total_hr, ROUND(SUM(active_energy_cal),0) as total_cal,
                       ROUND(AVG(hr_avg),0) as avg_hr
                FROM workouts WHERE year IN ({placeholders})
                GROUP BY workout_type ORDER BY cnt DESC
            """, scope_years).fetchall()
            total_w = sum(r["cnt"] for r in rows)
            total_h = round(sum(r["total_hr"] or 0 for r in rows), 1)
            conn.close()
            return {
                "answer": f"You logged **{total_w} workouts** totaling **{total_h} hours** in **{year_label}**:",
                "table": {
                    "headers": ["Workout Type", "Count", "Avg Duration", "Total Hours", "Total Cal", "Avg HR"],
                    "rows": [
                        [r["workout_type"], str(r["cnt"]), f"{r['avg_min']} min", f"{r['total_hr']} hrs",
                         f"{int(r['total_cal'] or 0):,}", f"{int(r['avg_hr'] or 0)} bpm"]
                        for r in rows
                    ],
                },
                "suggestions": ["What was my best month for workouts?", "Which day of the week do I work out most?"],
            }

    # 6. Top / Best / Worst / Highest / Lowest records
    if any(k in ql for k in ["top", "best", "highest", "most", "max", "record", "worst", "lowest", "least", "min"]):
        col = metrics[0] if metrics else "steps"
        meta = METRIC_META[col]
        asc = any(k in ql for k in ["worst", "lowest", "least", "min"])
        order = "ASC" if asc else "DESC"
        n_match = re.search(r"\btop\s+(\d+)\b", ql)
        limit = min(20, int(n_match.group(1))) if n_match else 5
        rows = conn.execute(f"""
            SELECT date, {col} as val FROM daily_metrics
            WHERE year IN ({placeholders}) AND {col} IS NOT NULL AND {col} > 0
            ORDER BY {col} {order} LIMIT ?
        """, [*scope_years, limit]).fetchall()
        conn.close()
        if not rows:
            return {"answer": f"No data found for **{meta['label']}** in {year_label}.", "suggestions": []}
        direction = "lowest" if asc else "highest"
        return {
            "answer": f"Here are your **{limit} {direction} {meta['label']}** days ({year_label}):",
            "table": {
                "headers": ["Rank", "Date", meta["label"]],
                "rows": [[f"#{i+1}", r["date"], fmt_val(col, r["val"])] for i, r in enumerate(rows)],
            },
            "suggestions": [f"How has my {meta['label'].lower()} trended over time?", "Give me a yearly breakdown"],
        }

    # 7. Metric-specific trend & stats
    if metrics:
        col = metrics[0]
        meta = METRIC_META[col]
        stat = conn.execute(f"""
            SELECT COUNT({col}) as n, AVG({col}) as avg_v, MIN({col}) as min_v, MAX({col}) as max_v, SUM({col}) as sum_v
            FROM daily_metrics WHERE year IN ({placeholders}) AND {col} IS NOT NULL
        """, scope_years).fetchone()
        monthly = conn.execute(f"""
            SELECT month, AVG({col}) as avg_v FROM daily_metrics
            WHERE year IN ({placeholders}) AND {col} IS NOT NULL
            GROUP BY month ORDER BY month DESC LIMIT 6
        """, scope_years).fetchall()
        conn.close()
        if not stat or not stat["n"]:
            return {"answer": f"No recorded values for **{meta['label']}** in {year_label}.", "suggestions": []}
        extra = f"\n- **Total:** {fmt_val(col, stat['sum_v'])}" if meta.get("sum_meaningful") else ""
        return {
            "answer": (
                f"**{meta['label']}** summary ({year_label}, {stat['n']} days tracked):\n"
                f"- **Daily Average:** {fmt_val(col, stat['avg_v'])}\n"
                f"- **Range:** {fmt_val(col, stat['min_v'])} → {fmt_val(col, stat['max_v'])}{extra}"
            ),
            "table": {
                "headers": ["Recent Month", f"Avg {meta['label']}"],
                "rows": [[r["month"], fmt_val(col, r["avg_v"])] for r in reversed(monthly)],
            },
            "suggestions": [
                f"Show my top 5 highest {meta['label'].lower()} days",
                "Compare my 2025 vs 2026 health stats",
            ],
        }

    # Fallback: helpful overview + prompt ideas
    conn.close()
    return {
        "answer": (
            "I can answer questions directly from your Apple Health database! Try asking:\n"
            "- *\"Give me a yearly breakdown\"*\n"
            "- *\"Compare my 2025 vs 2026 steps, sleep, and HRV\"*\n"
            "- *\"How do my workout days compare to rest days?\"*\n"
            "- *\"What was my best month for workouts?\"*\n"
            "- *\"Which day of the week am I most active?\"*\n"
            "- *\"Show my top 10 highest step days\"*\n"
            "- *\"How is my sleep and HRV trending?\"*\n\n"
            "*(Tip: You can also click the gear icon in Chat to optionally add a Gemini or OpenAI API key for open-ended AI coaching grounded in your data!)*"
        ),
        "suggestions": [
            "Give me a yearly breakdown",
            "Compare 2025 vs 2026",
            "How do workout days compare to rest days?",
            "What was my best month for workouts?",
        ],
    }


def call_llm_with_context(question: str, provider: str, api_key: str, selected_year: str) -> str:
    """Optional LLM mode grounded in compact SQLite summary context."""
    conn = get_db()
    yearly = [dict(r) for r in conn.execute("""
        SELECT year, COUNT(*) as days, ROUND(AVG(steps),0) as avg_steps,
               ROUND(AVG(active_energy_cal),0) as avg_active_cal,
               ROUND(AVG(sleep_total_min)/60.0,2) as avg_sleep_hr,
               ROUND(AVG(sleep_deep_min),0) as avg_deep_min,
               ROUND(AVG(sleep_rem_min),0) as avg_rem_min,
               ROUND(AVG(resting_hr),1) as avg_rhr,
               ROUND(AVG(hrv_ms),1) as avg_hrv,
               ROUND(AVG(vo2_max),1) as avg_vo2_max,
               SUM(workout_count) as workouts
        FROM daily_metrics GROUP BY year ORDER BY year ASC
    """).fetchall()]
    recent_months = [dict(r) for r in conn.execute("""
        SELECT month, ROUND(AVG(steps),0) as steps, ROUND(AVG(active_energy_cal),0) as cal,
               ROUND(AVG(sleep_total_min)/60.0,2) as sleep_hr, ROUND(AVG(resting_hr),1) as rhr,
               ROUND(AVG(hrv_ms),1) as hrv, SUM(workout_count) as workouts
        FROM daily_metrics GROUP BY month ORDER BY month DESC LIMIT 12
    """).fetchall()]
    wo_types = [dict(r) for r in conn.execute("""
        SELECT workout_type, COUNT(*) as count, ROUND(AVG(duration_min),1) as avg_min,
               ROUND(AVG(hr_avg),0) as avg_hr
        FROM workouts GROUP BY workout_type ORDER BY count DESC
    """).fetchall()]
    conn.close()

    system_prompt = (
        "You are a helpful personal health data analyst. Answer the user's question concisely using ONLY "
        "the Apple Health summary data provided below. Highlight clear trends, numbers, and actionable observations. "
        "Do not give medical diagnoses.\n\n"
        f"Selected dashboard year filter: {selected_year}\n"
        f"Yearly Summary: {json.dumps(yearly)}\n"
        f"Last 12 Months: {json.dumps(recent_months)}\n"
        f"Workouts by Type: {json.dumps(wo_types)}\n"
    )

    if provider == "gemini":
        url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent?key={api_key}"
        payload = json.dumps({
            "contents": [{"parts": [{"text": system_prompt + "\nUser question: " + question}]}]
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["candidates"][0]["content"]["parts"][0]["text"]
    elif provider == "openai":
        url = "https://api.openai.com/v1/chat/completions"
        payload = json.dumps({
            "model": "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": question},
            ],
        }).encode("utf-8")
        req = urllib.request.Request(
            url, data=payload,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        )
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return data["choices"][0]["message"]["content"]
    raise ValueError("Unsupported LLM provider")


@app.post("/api/chat")
def api_chat(req: ChatRequest):
    if req.api_key and req.llm_provider in ("gemini", "openai"):
        try:
            text = call_llm_with_context(req.question, req.llm_provider, req.api_key.strip(), req.year)
            return {"answer": text, "mode": req.llm_provider, "suggestions": []}
        except Exception as e:
            local = answer_locally(req.question, req.year)
            local["answer"] = f"*(LLM call failed: {e} — falling back to local engine)*\n\n" + local["answer"]
            local["mode"] = "local"
            return local
    res = answer_locally(req.question, req.year)
    res["mode"] = "local"
    return res


# ---------------------------------------------------------------------------
# Yearly Export Import Endpoints (Upload OR Local File Path)
# ---------------------------------------------------------------------------

def _run_import_job(job_id: str, xml_path: Path, cleanup: bool = False):
    def cb(pct, msg):
        IMPORT_JOBS[job_id]["progress"] = round(pct * 100)
        IMPORT_JOBS[job_id]["message"] = msg

    try:
        res = convert_export(xml_path, export_csvs=True, progress_cb=cb)
        IMPORT_JOBS[job_id].update({"status": "done", "progress": 100, "message": "Import complete!", "result": res})
    except Exception as e:
        IMPORT_JOBS[job_id].update({"status": "error", "message": str(e)})
    finally:
        if cleanup and xml_path.exists():
            try:
                xml_path.unlink()
            except OSError:
                pass


@app.post("/api/import/upload")
async def api_import_upload(request: Request):
    filename = request.headers.get("x-filename", "export.xml")
    job_id = str(uuid.uuid4())[:8]
    IMPORT_JOBS[job_id] = {"status": "running", "progress": 5, "message": f"Receiving {filename}..."}

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".xml")
    try:
        async for chunk in request.stream():
            tmp.write(chunk)
        tmp.close()
    except Exception as e:
        tmp.close()
        IMPORT_JOBS[job_id] = {"status": "error", "progress": 0, "message": str(e)}
        raise HTTPException(500, str(e))

    t = threading.Thread(target=_run_import_job, args=(job_id, Path(tmp.name), True), daemon=True)
    t.start()
    return {"job_id": job_id}


class PathImportRequest(BaseModel):
    path: str


@app.post("/api/import/path")
def api_import_path(req: PathImportRequest):
    p = Path(req.path).expanduser()
    if not p.is_absolute():
        p = BASE_DIR / p
    if not p.exists():
        raise HTTPException(404, f"File not found: {p}")
    job_id = str(uuid.uuid4())[:8]
    IMPORT_JOBS[job_id] = {"status": "running", "progress": 2, "message": f"Starting import of {p.name}..."}
    t = threading.Thread(target=_run_import_job, args=(job_id, p, False), daemon=True)
    t.start()
    return {"job_id": job_id}


@app.get("/api/import/status/{job_id}")
def api_import_status(job_id: str):
    if job_id not in IMPORT_JOBS:
        raise HTTPException(404, "Job not found")
    return IMPORT_JOBS[job_id]


@app.get("/api/download/{kind}")
def api_download(kind: str):
    files = {
        "daily": DATA_DIR / "health_daily_summary.csv",
        "workouts": DATA_DIR / "health_workouts.csv",
        "compact": DATA_DIR / "health_records_compact.csv",
    }
    p = files.get(kind)
    if not p or not p.exists():
        raise HTTPException(404, "CSV file not generated yet")
    return FileResponse(p, filename=p.name, media_type="text/csv")


if __name__ == "__main__":
    import uvicorn
    print("\n  Personal Health Dashboard running at: http://127.0.0.1:8765\n")
    uvicorn.run(app, host="127.0.0.1", port=8765, log_level="info")
