#!/usr/bin/env python3
"""
Apple Health export.xml Converter & SQLite Importer
---------------------------------------------------
Streams Apple Health export.xml using xml.parsers.expat (fast, low-memory) and produces:
  1. data/health.db                  - SQLite database for the personal dashboard (merges yearly exports cleanly)
  2. data/health_daily_summary.csv   - Excel-ready daily summary (~150 KB)
  3. data/health_workouts.csv        - All workouts with duration, calories, distance, HR (~30 KB)
  4. data/health_records_compact.csv - Compact raw records CSV strictly under 100 MB

Usage:
  python3 convert_export.py export.xml
  python3 convert_export.py /path/to/2027_export.xml --max-csv-mb 95
"""

import argparse
import csv
import datetime
import os
import sqlite3
import sys
import time
import xml.parsers.expat
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "health.db"

# Metrics summed per day (with Watch-priority deduplication to avoid Watch+iPhone double counting)
SUM_METRICS = {
    "HKQuantityTypeIdentifierStepCount": "steps",
    "HKQuantityTypeIdentifierDistanceWalkingRunning": "distance_mi",
    "HKQuantityTypeIdentifierActiveEnergyBurned": "active_energy_cal",
    "HKQuantityTypeIdentifierBasalEnergyBurned": "basal_energy_cal",
    "HKQuantityTypeIdentifierAppleExerciseTime": "exercise_min",
    "HKQuantityTypeIdentifierAppleStandTime": "stand_min",
    "HKQuantityTypeIdentifierFlightsClimbed": "flights_climbed",
    "HKQuantityTypeIdentifierTimeInDaylight": "daylight_min",
}

# Metrics averaged per day (also tracking min/max for HR)
AVG_METRICS = {
    "HKQuantityTypeIdentifierHeartRate": "heart_rate",
    "HKQuantityTypeIdentifierRestingHeartRate": "resting_hr",
    "HKQuantityTypeIdentifierWalkingHeartRateAverage": "walking_hr",
    "HKQuantityTypeIdentifierHeartRateVariabilitySDNN": "hrv_ms",
    "HKQuantityTypeIdentifierRespiratoryRate": "respiratory_rate",
    "HKQuantityTypeIdentifierVO2Max": "vo2_max",
    "HKQuantityTypeIdentifierBodyMass": "body_mass_lb",
    "HKQuantityTypeIdentifierWalkingSpeed": "walking_speed_mph",
    "HKQuantityTypeIdentifierWalkingStepLength": "walking_step_length_in",
    "HKQuantityTypeIdentifierWalkingAsymmetryPercentage": "walking_asymmetry_pct",
    "HKQuantityTypeIdentifierEnvironmentalAudioExposure": "env_audio_db",
    "HKQuantityTypeIdentifierHeadphoneAudioExposure": "headphone_audio_db",
}

SLEEP_MAP = {
    "HKCategoryValueSleepAnalysisAsleepCore": "sleep_core_min",
    "HKCategoryValueSleepAnalysisAsleepDeep": "sleep_deep_min",
    "HKCategoryValueSleepAnalysisAsleepREM": "sleep_rem_min",
    "HKCategoryValueSleepAnalysisAsleepUnspecified": "sleep_unspecified_min",
    "HKCategoryValueSleepAnalysisAwake": "sleep_awake_min",
}

# Short names for compact raw CSV (saves ~40% file size!)
SHORT_PREFIXES = (
    "HKQuantityTypeIdentifier",
    "HKCategoryTypeIdentifier",
    "HKDataType",
)


def short_type(raw_type: str) -> str:
    for p in SHORT_PREFIXES:
        if raw_type.startswith(p):
            return raw_type[len(p):]
    return raw_type


def short_workout_type(raw_type: str) -> str:
    if raw_type.startswith("HKWorkoutActivityType"):
        return raw_type[len("HKWorkoutActivityType"):]
    return raw_type


def parse_dt_fast(s: str) -> datetime.datetime:
    # Format: "2024-10-26 21:15:20 -0500" -> parse first 19 chars
    return datetime.datetime(
        int(s[0:4]), int(s[5:7]), int(s[8:10]),
        int(s[11:13]), int(s[14:16]), int(s[17:19])
    )


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS daily_metrics (
        date TEXT PRIMARY KEY,
        year INTEGER NOT NULL,
        month TEXT NOT NULL,
        day_of_week INTEGER NOT NULL,
        steps REAL,
        distance_mi REAL,
        active_energy_cal REAL,
        active_energy_goal REAL,
        basal_energy_cal REAL,
        exercise_min REAL,
        exercise_goal REAL,
        stand_hours REAL,
        stand_hours_goal REAL,
        stand_min REAL,
        flights_climbed REAL,
        daylight_min REAL,
        hr_avg REAL,
        hr_min REAL,
        hr_max REAL,
        resting_hr REAL,
        walking_hr REAL,
        hrv_ms REAL,
        respiratory_rate REAL,
        vo2_max REAL,
        body_mass_lb REAL,
        walking_speed_mph REAL,
        walking_step_length_in REAL,
        walking_asymmetry_pct REAL,
        env_audio_db REAL,
        headphone_audio_db REAL,
        sleep_total_min REAL,
        sleep_core_min REAL,
        sleep_deep_min REAL,
        sleep_rem_min REAL,
        sleep_unspecified_min REAL,
        sleep_awake_min REAL,
        workout_count INTEGER DEFAULT 0,
        workout_duration_min REAL DEFAULT 0,
        workout_calories REAL DEFAULT 0
    );

    CREATE INDEX IF NOT EXISTS idx_daily_year ON daily_metrics(year);
    CREATE INDEX IF NOT EXISTS idx_daily_month ON daily_metrics(month);

    CREATE TABLE IF NOT EXISTS workouts (
        id TEXT PRIMARY KEY,
        date TEXT NOT NULL,
        year INTEGER NOT NULL,
        month TEXT NOT NULL,
        start_time TEXT NOT NULL,
        end_time TEXT NOT NULL,
        workout_type TEXT NOT NULL,
        duration_min REAL,
        active_energy_cal REAL,
        basal_energy_cal REAL,
        distance_mi REAL,
        hr_avg REAL,
        hr_min REAL,
        hr_max REAL,
        source_name TEXT
    );

    CREATE INDEX IF NOT EXISTS idx_workouts_date ON workouts(date);
    CREATE INDEX IF NOT EXISTS idx_workouts_year ON workouts(year);
    CREATE INDEX IF NOT EXISTS idx_workouts_type ON workouts(workout_type);

    CREATE TABLE IF NOT EXISTS imports (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        imported_at TEXT NOT NULL,
        source_file TEXT NOT NULL,
        export_date TEXT,
        date_min TEXT,
        date_max TEXT,
        total_records INTEGER,
        total_workouts INTEGER,
        total_days INTEGER,
        parse_seconds REAL
    );
    """)
    conn.commit()


def is_watch_source(source: str) -> bool:
    return "watch" in source.lower()


def merge_intervals(intervals: list[tuple[float, float]]) -> float:
    """Merge overlapping [start, end] timestamp intervals and return total minutes."""
    if not intervals:
        return 0.0
    intervals.sort()
    total_sec = 0.0
    cur_s, cur_e = intervals[0]
    for s, e in intervals[1:]:
        if s <= cur_e:
            if e > cur_e:
                cur_e = e
        else:
            total_sec += (cur_e - cur_s)
            cur_s, cur_e = s, e
    total_sec += (cur_e - cur_s)
    return total_sec / 60.0


def convert_export(
    xml_path: str | Path,
    db_path: Path = DB_PATH,
    export_csvs: bool = True,
    max_csv_mb: float = 95.0,
    progress_cb=None,
) -> dict:
    """Parse export.xml, upsert into SQLite, and optionally write compact CSVs (< max_csv_mb)."""
    xml_path = Path(xml_path)
    if not xml_path.exists():
        raise FileNotFoundError(f"Export file not found: {xml_path}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    file_size = xml_path.stat().st_size

    # Daily accumulators
    # sum_by_source[date][metric][is_watch] = sum
    sum_by_source = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))  # [other_sum, watch_sum]
    # avg_acc[date][metric] = [sum, count, min, max]
    avg_acc = defaultdict(lambda: defaultdict(lambda: [0.0, 0, float("inf"), float("-inf")]))
    # sleep_intervals[wake_date][stage_col] = list of (start_ts, end_ts)
    sleep_intervals = defaultdict(lambda: defaultdict(list))
    # activity_summaries[date] = dict
    activity_summaries = {}
    # workouts list
    workouts = []

    export_date = None
    total_records = 0
    date_min = None
    date_max = None

    # Compact raw CSV writer (written in a single streaming pass!)
    compact_csv_path = DATA_DIR / "health_records_compact.csv"
    max_bytes = int(max_csv_mb * 1024 * 1024)
    csv_file = None
    csv_writer = None
    csv_bytes_written = 0
    csv_rows_written = 0
    csv_truncated = False

    if export_csvs:
        csv_file = open(compact_csv_path, "w", newline="", encoding="utf-8")
        csv_writer = csv.writer(csv_file)
        header = ["type", "start", "end", "value", "unit", "source"]
        csv_writer.writerow(header)
        csv_bytes_written = len(",".join(header)) + 1

    # State for current <Workout> element
    current_workout = None

    def start_el(name, attrs):
        nonlocal export_date, total_records, date_min, date_max
        nonlocal current_workout, csv_bytes_written, csv_rows_written, csv_truncated

        if name == "Record":
            total_records += 1
            rtype = attrs.get("type", "")
            sdate_str = attrs.get("startDate", "")
            edate_str = attrs.get("endDate", "")
            val_str = attrs.get("value", "")
            unit = attrs.get("unit", "")
            source = attrs.get("sourceName", "")

            if len(sdate_str) >= 10:
                day = sdate_str[:10]
                if date_min is None or day < date_min:
                    date_min = day
                if date_max is None or day > date_max:
                    date_max = day

                # Write to compact raw CSV if under size cap
                # Skip ultra-noisy PhysicalEffort if we're getting close to cap, or write all while under max_bytes
                if csv_writer is not None and not csv_truncated:
                    stype = short_type(rtype)
                    s_short = sdate_str[:19]
                    e_short = edate_str[:19] if edate_str else ""
                    v_short = val_str.replace("HKCategoryValueSleepAnalysis", "") if rtype == "HKCategoryTypeIdentifierSleepAnalysis" else val_str
                    # Estimate bytes
                    row_est = len(stype) + len(s_short) + len(e_short) + len(v_short) + len(unit) + len(source) + 8
                    if csv_bytes_written + row_est < max_bytes:
                        csv_writer.writerow([stype, s_short, e_short, v_short, unit, source])
                        csv_bytes_written += row_est
                        csv_rows_written += 1
                    else:
                        csv_truncated = True

                # Aggregate into daily buckets
                if rtype in SUM_METRICS:
                    try:
                        v = float(val_str)
                        col = SUM_METRICS[rtype]
                        idx = 1 if is_watch_source(source) else 0
                        sum_by_source[day][col][idx] += v
                    except ValueError:
                        pass
                elif rtype in AVG_METRICS:
                    try:
                        v = float(val_str)
                        col = AVG_METRICS[rtype]
                        acc = avg_acc[day][col]
                        acc[0] += v
                        acc[1] += 1
                        if v < acc[2]:
                            acc[2] = v
                        if v > acc[3]:
                            acc[3] = v
                    except ValueError:
                        pass
                elif rtype == "HKCategoryTypeIdentifierSleepAnalysis":
                    stage_col = SLEEP_MAP.get(val_str)
                    if stage_col and len(sdate_str) >= 19 and len(edate_str) >= 19:
                        try:
                            dt_s = parse_dt_fast(sdate_str)
                            dt_e = parse_dt_fast(edate_str)
                            if dt_e > dt_s:
                                # Attribute overnight sleep starting >= 18:00 to next day (wake-up date)
                                wake_date = (dt_s + datetime.timedelta(days=1)).strftime("%Y-%m-%d") if dt_s.hour >= 18 else dt_s.strftime("%Y-%m-%d")
                                sleep_intervals[wake_date][stage_col].append((dt_s.timestamp(), dt_e.timestamp()))
                        except ValueError:
                            pass

        elif name == "ActivitySummary":
            d = attrs.get("dateComponents", "")
            if len(d) == 10 and not d.startswith("1969"):
                def _f(k):
                    try:
                        return float(attrs.get(k, ""))
                    except ValueError:
                        return None
                activity_summaries[d] = {
                    "active_energy_cal": _f("activeEnergyBurned"),
                    "active_energy_goal": _f("activeEnergyBurnedGoal"),
                    "exercise_min": _f("appleExerciseTime"),
                    "exercise_goal": _f("appleExerciseTimeGoal"),
                    "stand_hours": _f("appleStandHours"),
                    "stand_hours_goal": _f("appleStandHoursGoal"),
                }

        elif name == "Workout":
            sdate = attrs.get("startDate", "")
            edate = attrs.get("endDate", "")
            wtype = short_workout_type(attrs.get("workoutActivityType", "Other"))
            dur = None
            try:
                dur = float(attrs.get("duration", ""))
                if attrs.get("durationUnit") == "s":
                    dur /= 60.0
            except ValueError:
                pass
            cal = None
            try:
                cal = float(attrs.get("totalEnergyBurned", ""))
            except ValueError:
                pass
            dist = None
            try:
                dist = float(attrs.get("totalDistance", ""))
                if attrs.get("totalDistanceUnit") == "km":
                    dist *= 0.621371
            except ValueError:
                pass
            current_workout = {
                "id": f"{sdate[:19]}|{wtype}",
                "date": sdate[:10],
                "year": int(sdate[:4]) if len(sdate) >= 4 else 0,
                "month": sdate[:7],
                "start_time": sdate[:19],
                "end_time": edate[:19],
                "workout_type": wtype,
                "duration_min": dur,
                "active_energy_cal": cal,
                "basal_energy_cal": None,
                "distance_mi": dist,
                "hr_avg": None,
                "hr_min": None,
                "hr_max": None,
                "source_name": attrs.get("sourceName", ""),
            }

        elif name == "WorkoutStatistics" and current_workout is not None:
            st = attrs.get("type", "")
            if st == "HKQuantityTypeIdentifierActiveEnergyBurned":
                try:
                    current_workout["active_energy_cal"] = float(attrs.get("sum", ""))
                except ValueError:
                    pass
            elif st == "HKQuantityTypeIdentifierBasalEnergyBurned":
                try:
                    current_workout["basal_energy_cal"] = float(attrs.get("sum", ""))
                except ValueError:
                    pass
            elif st == "HKQuantityTypeIdentifierDistanceWalkingRunning":
                try:
                    dval = float(attrs.get("sum", ""))
                    if attrs.get("unit") == "km":
                        dval *= 0.621371
                    current_workout["distance_mi"] = dval
                except ValueError:
                    pass
            elif st == "HKQuantityTypeIdentifierHeartRate":
                for k, field in (("average", "hr_avg"), ("minimum", "hr_min"), ("maximum", "hr_max")):
                    if k in attrs:
                        try:
                            current_workout[field] = float(attrs[k])
                        except ValueError:
                            pass

        elif name == "ExportDate":
            export_date = attrs.get("value")

    def end_el(name):
        nonlocal current_workout
        if name == "Workout" and current_workout is not None:
            if current_workout["date"]:
                workouts.append(current_workout)
            current_workout = None

    parser = xml.parsers.expat.ParserCreate()
    parser.StartElementHandler = start_el
    parser.EndElementHandler = end_el

    bytes_read = 0
    chunk_size = 2 * 1024 * 1024  # 2 MB chunks
    with open(xml_path, "rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            parser.Parse(chunk, False)
            bytes_read += len(chunk)
            if progress_cb and file_size > 0:
                progress_cb(min(0.85, bytes_read / file_size * 0.85), f"Parsing XML ({bytes_read / 1e6:.0f} / {file_size / 1e6:.0f} MB)...")
    parser.Parse(b"", True)

    if csv_file is not None:
        csv_file.close()

    if progress_cb:
        progress_cb(0.88, "Aggregating daily metrics & saving to SQLite...")

    # Aggregate workouts by date
    wo_by_day = defaultdict(lambda: [0, 0.0, 0.0])  # count, duration, calories
    for w in workouts:
        d = w["date"]
        wo_by_day[d][0] += 1
        wo_by_day[d][1] += w["duration_min"] or 0.0
        wo_by_day[d][2] += w["active_energy_cal"] or 0.0

    # Union of all dates
    all_dates = sorted(
        set(sum_by_source.keys())
        | set(avg_acc.keys())
        | set(sleep_intervals.keys())
        | set(activity_summaries.keys())
        | set(wo_by_day.keys())
    )

    conn = sqlite3.connect(db_path)
    init_db(conn)

    # Upsert daily metrics
    daily_rows = []
    for d in all_dates:
        try:
            dt = datetime.date.fromisoformat(d)
        except ValueError:
            continue

        s_day = sum_by_source.get(d, {})
        a_day = avg_acc.get(d, {})
        sl_day = sleep_intervals.get(d, {})
        as_day = activity_summaries.get(d, {})
        w_day = wo_by_day.get(d, [0, 0.0, 0.0])

        def get_sum(col):
            if col not in s_day:
                return None
            other_v, watch_v = s_day[col]
            # Prefer Apple Watch total when present to avoid Watch+iPhone double counting
            val = watch_v if watch_v > 0 else other_v
            return round(val, 2) if val > 0 else None

        def get_avg(col):
            if col not in a_day or a_day[col][1] == 0:
                return None
            return round(a_day[col][0] / a_day[col][1], 2)

        hr_acc = a_day.get("heart_rate")
        hr_avg = round(hr_acc[0] / hr_acc[1], 1) if hr_acc and hr_acc[1] else None
        hr_min = round(hr_acc[2], 1) if hr_acc and hr_acc[1] else None
        hr_max = round(hr_acc[3], 1) if hr_acc and hr_acc[1] else None

        # Prefer official Apple ActivitySummary totals for Move/Exercise/Stand when available
        active_cal = as_day.get("active_energy_cal") if as_day.get("active_energy_cal") is not None else get_sum("active_energy_cal")
        exercise_min = as_day.get("exercise_min") if as_day.get("exercise_min") is not None else get_sum("exercise_min")

        # Sleep stages (merged intervals to eliminate overlaps)
        s_core = round(merge_intervals(sl_day["sleep_core_min"]), 1) if "sleep_core_min" in sl_day else None
        s_deep = round(merge_intervals(sl_day["sleep_deep_min"]), 1) if "sleep_deep_min" in sl_day else None
        s_rem = round(merge_intervals(sl_day["sleep_rem_min"]), 1) if "sleep_rem_min" in sl_day else None
        s_unsp = round(merge_intervals(sl_day["sleep_unspecified_min"]), 1) if "sleep_unspecified_min" in sl_day else None
        s_awake = round(merge_intervals(sl_day["sleep_awake_min"]), 1) if "sleep_awake_min" in sl_day else None

        # Total asleep = union of all asleep intervals (core + deep + rem + unspecified)
        asleep_all = []
        for k in ("sleep_core_min", "sleep_deep_min", "sleep_rem_min", "sleep_unspecified_min"):
            if k in sl_day:
                asleep_all.extend(sl_day[k])
        s_total = round(merge_intervals(asleep_all), 1) if asleep_all else None

        daily_rows.append((
            d, dt.year, d[:7], dt.weekday(),
            get_sum("steps"),
            get_sum("distance_mi"),
            round(active_cal, 1) if active_cal is not None else None,
            as_day.get("active_energy_goal"),
            get_sum("basal_energy_cal"),
            round(exercise_min, 1) if exercise_min is not None else None,
            as_day.get("exercise_goal"),
            as_day.get("stand_hours"),
            as_day.get("stand_hours_goal"),
            get_sum("stand_min"),
            get_sum("flights_climbed"),
            get_sum("daylight_min"),
            hr_avg, hr_min, hr_max,
            get_avg("resting_hr"),
            get_avg("walking_hr"),
            get_avg("hrv_ms"),
            get_avg("respiratory_rate"),
            get_avg("vo2_max"),
            get_avg("body_mass_lb"),
            get_avg("walking_speed_mph"),
            get_avg("walking_step_length_in"),
            get_avg("walking_asymmetry_pct"),
            get_avg("env_audio_db"),
            get_avg("headphone_audio_db"),
            s_total, s_core, s_deep, s_rem, s_unsp, s_awake,
            w_day[0], round(w_day[1], 1), round(w_day[2], 1),
        ))

    conn.executemany("""
        INSERT OR REPLACE INTO daily_metrics (
            date, year, month, day_of_week,
            steps, distance_mi, active_energy_cal, active_energy_goal, basal_energy_cal,
            exercise_min, exercise_goal, stand_hours, stand_hours_goal, stand_min,
            flights_climbed, daylight_min,
            hr_avg, hr_min, hr_max, resting_hr, walking_hr, hrv_ms,
            respiratory_rate, vo2_max, body_mass_lb,
            walking_speed_mph, walking_step_length_in, walking_asymmetry_pct,
            env_audio_db, headphone_audio_db,
            sleep_total_min, sleep_core_min, sleep_deep_min, sleep_rem_min, sleep_unspecified_min, sleep_awake_min,
            workout_count, workout_duration_min, workout_calories
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    """, daily_rows)

    conn.executemany("""
        INSERT OR REPLACE INTO workouts (
            id, date, year, month, start_time, end_time, workout_type,
            duration_min, active_energy_cal, basal_energy_cal, distance_mi,
            hr_avg, hr_min, hr_max, source_name
        ) VALUES (
            :id, :date, :year, :month, :start_time, :end_time, :workout_type,
            :duration_min, :active_energy_cal, :basal_energy_cal, :distance_mi,
            :hr_avg, :hr_min, :hr_max, :source_name
        )
    """, workouts)

    elapsed = round(time.time() - t0, 2)
    conn.execute("""
        INSERT INTO imports (imported_at, source_file, export_date, date_min, date_max, total_records, total_workouts, total_days, parse_seconds)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        datetime.datetime.now().isoformat(timespec="seconds"),
        xml_path.name,
        export_date,
        date_min,
        date_max,
        total_records,
        len(workouts),
        len(daily_rows),
        elapsed,
    ))
    conn.commit()

    # Export clean Excel-ready summary CSVs from the merged SQLite database
    if export_csvs:
        if progress_cb:
            progress_cb(0.94, "Writing Excel-ready summary CSVs...")
        export_summary_csvs(conn)

    conn.close()

    compact_size_mb = round(compact_csv_path.stat().st_size / (1024 * 1024), 2) if compact_csv_path.exists() else 0
    daily_csv_path = DATA_DIR / "health_daily_summary.csv"
    workouts_csv_path = DATA_DIR / "health_workouts.csv"

    result = {
        "status": "ok",
        "elapsed_seconds": elapsed,
        "export_date": export_date,
        "date_min": date_min,
        "date_max": date_max,
        "total_records": total_records,
        "total_days": len(daily_rows),
        "total_workouts": len(workouts),
        "db_path": str(db_path),
        "db_size_mb": round(db_path.stat().st_size / (1024 * 1024), 2),
        "daily_csv": str(daily_csv_path),
        "daily_csv_kb": round(daily_csv_path.stat().st_size / 1024, 1) if daily_csv_path.exists() else 0,
        "workouts_csv": str(workouts_csv_path),
        "workouts_csv_kb": round(workouts_csv_path.stat().st_size / 1024, 1) if workouts_csv_path.exists() else 0,
        "compact_csv": str(compact_csv_path),
        "compact_csv_mb": compact_size_mb,
        "compact_csv_rows": csv_rows_written,
        "compact_csv_truncated": csv_truncated,
    }
    if progress_cb:
        progress_cb(1.0, "Import complete!")
    return result


def export_summary_csvs(conn: sqlite3.Connection) -> None:
    """Export daily_metrics and workouts tables to clean Excel-ready CSVs."""
    cur = conn.cursor()

    # 1. Daily Summary CSV
    cur.execute("SELECT * FROM daily_metrics ORDER BY date ASC")
    cols = [d[0] for d in cur.description]
    with open(DATA_DIR / "health_daily_summary.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(cur.fetchall())

    # 2. Workouts CSV
    cur.execute("SELECT * FROM workouts ORDER BY start_time ASC")
    wcols = [d[0] for d in cur.description]
    with open(DATA_DIR / "health_workouts.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(wcols)
        w.writerows(cur.fetchall())


def main():
    ap = argparse.ArgumentParser(description="Convert Apple Health export.xml to compact CSVs (<100 MB) and SQLite DB.")
    ap.add_argument("xml_file", nargs="?", default="export.xml", help="Path to Apple Health export.xml (default: export.xml)")
    ap.add_argument("--max-csv-mb", type=float, default=95.0, help="Max size in MB for the raw compact CSV (default: 95)")
    ap.add_argument("--no-csv", action="store_true", help="Skip generating CSVs (update SQLite only)")
    args = ap.parse_args()

    print(f"Converting {args.xml_file}...")
    res = convert_export(args.xml_file, export_csvs=not args.no_csv, max_csv_mb=args.max_csv_mb)
    print("\nDone in {elapsed_seconds}s!".format(**res))
    print(f"  Date range:       {res['date_min']} -> {res['date_max']} ({res['total_days']} days)")
    print(f"  Records parsed:   {res['total_records']:,}")
    print(f"  Workouts parsed:  {res['total_workouts']:,}")
    print(f"  SQLite DB:        {res['db_path']} ({res['db_size_mb']} MB)")
    if not args.no_csv:
        print(f"  Daily CSV:        {res['daily_csv']} ({res['daily_csv_kb']} KB)  <-- Best for Excel!")
        print(f"  Workouts CSV:     {res['workouts_csv']} ({res['workouts_csv_kb']} KB)")
        trunc_note = " (capped at limit)" if res["compact_csv_truncated"] else " (all records)"
        print(f"  Compact Raw CSV:  {res['compact_csv']} ({res['compact_csv_mb']} MB, {res['compact_csv_rows']:,} rows){trunc_note}")


if __name__ == "__main__":
    main()
