/**
 * Client-Side IndexedDB + Health Analytics + Instant Q&A + CSV Exporter
 * ---------------------------------------------------------------------
 * 100% browser-local. Zero server storage.
 */

export const METRIC_META = {
  steps: { label: "Steps", unit: "steps", sum: true, color: "#ff9f0a" },
  active_energy_cal: { label: "Active Calories", unit: "kcal", sum: true, color: "#ff375f" },
  basal_energy_cal: { label: "Resting Calories", unit: "kcal", sum: true, color: "#ff6482" },
  distance_mi: { label: "Walking/Running Distance", unit: "mi", sum: true, color: "#30d158" },
  exercise_min: { label: "Exercise Minutes", unit: "min", sum: true, color: "#32d74b" },
  stand_hours: { label: "Stand Hours", unit: "hrs", sum: false, color: "#64d2ff" },
  sleep_total_min: { label: "Total Sleep", unit: "hrs", scale: 1 / 60, sum: false, color: "#5e5ce6" },
  sleep_deep_min: { label: "Deep Sleep", unit: "min", sum: false, color: "#4b48c8" },
  sleep_rem_min: { label: "REM Sleep", unit: "min", sum: false, color: "#64d2ff" },
  sleep_core_min: { label: "Core Sleep", unit: "min", sum: false, color: "#7d7aff" },
  resting_hr: { label: "Resting Heart Rate", unit: "bpm", sum: false, color: "#ff2d55" },
  hr_avg: { label: "Average Heart Rate", unit: "bpm", sum: false, color: "#ff453a" },
  walking_hr: { label: "Walking Heart Rate", unit: "bpm", sum: false, color: "#ff6961" },
  hrv_ms: { label: "Heart Rate Variability (HRV)", unit: "ms", sum: false, color: "#bf5af2" },
  respiratory_rate: { label: "Respiratory Rate", unit: "br/min", sum: false, color: "#5ac8fa" },
  vo2_max: { label: "Cardio Fitness (VO2 Max)", unit: "mL/kg·min", sum: false, color: "#30d158" },
  daylight_min: { label: "Time in Daylight", unit: "min", sum: true, color: "#ffd60a" },
  flights_climbed: { label: "Flights Climbed", unit: "flights", sum: true, color: "#ff9f0a" },
  walking_speed_mph: { label: "Walking Speed", unit: "mph", sum: false, color: "#64d2ff" },
  env_audio_db: { label: "Environmental Audio", unit: "dB", sum: false, color: "#ac8e68" },
  headphone_audio_db: { label: "Headphone Audio", unit: "dB", sum: false, color: "#ffd60a" },
  workout_duration_min: { label: "Workout Duration", unit: "min", sum: true, color: "#30d158" },
  workout_calories: { label: "Workout Calories", unit: "kcal", sum: true, color: "#ff375f" },
};

const DOW_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const DB_NAME = "PrivateAppleHealthDB_v1";

function openDB() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains("daily")) db.createObjectStore("daily", { keyPath: "date" });
      if (!db.objectStoreNames.contains("workouts")) db.createObjectStore("workouts", { keyPath: "id" });
      if (!db.objectStoreNames.contains("imports")) db.createObjectStore("imports", { keyPath: "id", autoIncrement: true });
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

export async function saveImportToIDB(dailyRows, workouts, meta) {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(["daily", "workouts", "imports"], "readwrite");
    const ds = tx.objectStore("daily");
    const ws = tx.objectStore("workouts");
    const is = tx.objectStore("imports");
    for (const r of dailyRows) ds.put(r);
    for (const w of workouts) ws.put(w);
    is.add(meta);
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

export async function loadAllFromIDB() {
  const db = await openDB();
  const readStore = (name) =>
    new Promise((resolve, reject) => {
      const req = db.transaction(name, "readonly").objectStore(name).getAll();
      req.onsuccess = () => resolve(req.result || []);
      req.onerror = () => reject(req.error);
    });
  const [daily, workouts, imports] = await Promise.all([
    readStore("daily"),
    readStore("workouts"),
    readStore("imports"),
  ]);
  daily.sort((a, b) => a.date.localeCompare(b.date));
  workouts.sort((a, b) => a.start_time.localeCompare(b.start_time));
  imports.sort((a, b) => (b.id || 0) - (a.id || 0));
  return { daily, workouts, imports };
}

export async function clearAllIDB() {
  const db = await openDB();
  return new Promise((resolve, reject) => {
    const tx = db.transaction(["daily", "workouts", "imports"], "readwrite");
    tx.objectStore("daily").clear();
    tx.objectStore("workouts").clear();
    tx.objectStore("imports").clear();
    tx.oncomplete = () => resolve();
    tx.onerror = () => reject(tx.error);
  });
}

// --- Math & Aggregation Helpers ---
const avg = (arr) => {
  const v = arr.filter((x) => x !== null && x !== undefined && !Number.isNaN(x));
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
};
const sum = (arr) => arr.reduce((a, b) => a + (b || 0), 0);
const rnd = (v, d = 1) => (v === null || v === undefined ? null : Math.round(v * 10 ** d) / 10 ** d);
const pctDelta = (cur, prev) => (cur == null || prev == null || prev === 0 ? null : rnd(((cur - prev) / Math.abs(prev)) * 100, 1));

function pearsonR(xs, ys) {
  const n = xs.length;
  if (n < 5) return null;
  const mx = xs.reduce((a, b) => a + b, 0) / n;
  const my = ys.reduce((a, b) => a + b, 0) / n;
  let num = 0, dx = 0, dy = 0;
  for (let i = 0; i < n; i++) {
    num += (xs[i] - mx) * (ys[i] - my);
    dx += (xs[i] - mx) ** 2;
    dy += (ys[i] - my) ** 2;
  }
  return dx && dy ? rnd(num / Math.sqrt(dx * dy), 3) : null;
}

function isoWeek(dateStr) {
  const dt = new Date(dateStr + "T12:00:00Z");
  const jan1 = new Date(Date.UTC(dt.getUTCFullYear(), 0, 1));
  const week = Math.floor(((dt - jan1) / 86400000 + jan1.getUTCDay()) / 7);
  return `${dt.getUTCFullYear()}-W${String(week).padStart(2, "0")}`;
}

export function filterByYear(rows, year) {
  return year === "all" ? rows : rows.filter((r) => String(r.year) === String(year));
}

export function computeOverview(daily, year) {
  const years = [...new Set(daily.map((r) => r.year))].sort((a, b) => b - a);
  const rows = filterByYear(daily, year);

  const summarize = (list) => {
    const moveTracked = list.filter((r) => r.active_energy_goal > 0);
    const moveClosed = moveTracked.filter((r) => (r.active_energy_cal || 0) >= r.active_energy_goal);
    return {
      days: list.length,
      date_min: list[0]?.date || null,
      date_max: list[list.length - 1]?.date || null,
      avg_steps: rnd(avg(list.map((r) => r.steps)), 0),
      total_steps: rnd(sum(list.map((r) => r.steps)), 0),
      avg_active_cal: rnd(avg(list.map((r) => r.active_energy_cal)), 0),
      avg_exercise_min: rnd(avg(list.map((r) => r.exercise_min)), 1),
      avg_sleep_hr: rnd((avg(list.map((r) => r.sleep_total_min)) ?? 0) / 60 || null, 2),
      avg_resting_hr: rnd(avg(list.map((r) => r.resting_hr)), 1),
      avg_hrv_ms: rnd(avg(list.map((r) => r.hrv_ms)), 1),
      total_workouts: sum(list.map((r) => r.workout_count)),
      total_workout_hrs: rnd(sum(list.map((r) => r.workout_duration_min)) / 60, 1),
      move_closed: moveClosed.length,
      move_tracked: moveTracked.length,
    };
  };

  const kpis = summarize(rows);
  const deltas = {};
  if (year !== "all") {
    const prevY = Number(year) - 1;
    if (years.includes(prevY)) {
      const pk = summarize(filterByYear(daily, prevY));
      for (const k of ["avg_steps", "avg_active_cal", "avg_sleep_hr", "avg_resting_hr", "avg_hrv_ms", "total_workouts"]) {
        deltas[k] = pctDelta(kpis[k], pk[k]);
      }
    }
  }
  return { years, kpis, deltas };
}

export function computeTimeseries(daily, metric, year, granularity) {
  const meta = METRIC_META[metric] || METRIC_META.steps;
  const scale = meta.scale || 1;
  const rows = filterByYear(daily, year);

  if (granularity === "day") {
    const labels = rows.map((r) => r.date);
    const values = rows.map((r) => (r[metric] != null ? rnd(r[metric] * scale, 2) : null));
    const rolling7 = values.map((_, i) => {
      const w = values.slice(Math.max(0, i - 6), i + 1).filter((v) => v != null);
      return w.length ? rnd(w.reduce((a, b) => a + b, 0) / w.length, 2) : null;
    });
    return { meta, labels, values, rolling7 };
  }

  const buckets = new Map();
  const isSum = granularity === "month" && (metric === "workout_duration_min" || metric === "workout_calories");
  for (const r of rows) {
    const key = granularity === "week" ? isoWeek(r.date) : r.month;
    if (!buckets.has(key)) buckets.set(key, []);
    if (r[metric] != null) buckets.get(key).push(r[metric]);
  }
  const labels = [...buckets.keys()].sort();
  const values = labels.map((k) => {
    const arr = buckets.get(k);
    if (!arr.length) return null;
    const raw = isSum ? sum(arr) : avg(arr);
    return rnd(raw * scale, 2);
  });
  return { meta, labels, values, rolling7: null };
}

export function computeYearlyBreakdown(daily) {
  const years = [...new Set(daily.map((r) => r.year))].sort((a, b) => a - b);
  return years.map((y) => {
    const list = daily.filter((r) => r.year === y);
    const mt = list.filter((r) => r.active_energy_goal > 0);
    const mc = mt.filter((r) => (r.active_energy_cal || 0) >= r.active_energy_goal);
    const avgSl = avg(list.map((r) => r.sleep_total_min));
    return {
      year: y,
      days: list.length,
      avg_steps: rnd(avg(list.map((r) => r.steps)), 0),
      total_distance_mi: rnd(sum(list.map((r) => r.distance_mi)), 1),
      avg_active_cal: rnd(avg(list.map((r) => r.active_energy_cal)), 0),
      avg_sleep_hr: avgSl != null ? rnd(avgSl / 60, 2) : null,
      avg_deep_min: rnd(avg(list.map((r) => r.sleep_deep_min)), 0),
      avg_rem_min: rnd(avg(list.map((r) => r.sleep_rem_min)), 0),
      avg_resting_hr: rnd(avg(list.map((r) => r.resting_hr)), 1),
      avg_hrv_ms: rnd(avg(list.map((r) => r.hrv_ms)), 1),
      avg_vo2_max: rnd(avg(list.map((r) => r.vo2_max)), 1),
      total_workouts: sum(list.map((r) => r.workout_count)),
      total_workout_hrs: rnd(sum(list.map((r) => r.workout_duration_min)) / 60, 1),
      move_ring_pct: mt.length ? rnd((mc.length / mt.length) * 100, 1) : null,
    };
  });
}

export function computeSleep(daily, year) {
  const rows = filterByYear(daily, year).filter((r) => r.sleep_total_min != null);
  const byM = new Map();
  for (const r of rows) {
    if (!byM.has(r.month)) byM.set(r.month, []);
    byM.get(r.month).push(r);
  }
  const series = [...byM.keys()].sort().map((m) => {
    const l = byM.get(m);
    return {
      label: m,
      deep_hr: rnd((avg(l.map((r) => r.sleep_deep_min)) || 0) / 60, 2),
      core_hr: rnd((avg(l.map((r) => r.sleep_core_min)) || 0) / 60, 2),
      rem_hr: rnd((avg(l.map((r) => r.sleep_rem_min)) || 0) / 60, 2),
    };
  });
  const avgTot = avg(rows.map((r) => r.sleep_total_min));
  return {
    summary: {
      nights: rows.length,
      avg_total_hr: avgTot != null ? rnd(avgTot / 60, 2) : null,
      avg_deep_min: rnd(avg(rows.map((r) => r.sleep_deep_min)), 0),
      avg_rem_min: rnd(avg(rows.map((r) => r.sleep_rem_min)), 0),
      pct_7h_plus: rows.length ? rnd((rows.filter((r) => r.sleep_total_min >= 420).length / rows.length) * 100, 1) : 0,
    },
    series,
  };
}

export function computeWorkouts(workouts, year) {
  const rows = filterByYear(workouts, year);
  const byM = new Map();
  const byT = new Map();
  for (const w of rows) {
    byM.set(w.month, (byM.get(w.month) || 0) + 1);
    const t = byT.get(w.workout_type) || { workout_type: w.workout_type, count: 0, mins: 0, cal: 0, hrs: [] };
    t.count++;
    t.mins += w.duration_min || 0;
    t.cal += w.active_energy_cal || 0;
    if (w.hr_avg) t.hrs.push(w.hr_avg);
    byT.set(w.workout_type, t);
  }
  return {
    by_month: [...byM.keys()].sort().map((m) => ({ month: m, count: byM.get(m) })),
    by_type: [...byT.values()].sort((a, b) => b.count - a.count),
    recent: [...rows].reverse().slice(0, 100),
  };
}

export function computeRings(daily, year) {
  const rows = filterByYear(daily, year).filter((r) => r.active_energy_goal > 0);
  let best = 0, cur = 0, all3 = 0;
  for (const r of rows) {
    const ok =
      (r.active_energy_cal || 0) >= (r.active_energy_goal || 1e9) &&
      (r.exercise_min || 0) >= (r.exercise_goal || 1e9) &&
      (r.stand_hours || 0) >= (r.stand_hours_goal || 1e9);
    if (ok) {
      all3++;
      cur++;
      if (cur > best) best = cur;
    } else {
      cur = 0;
    }
  }
  return { days: rows.slice(-366), total_tracked: rows.length, all_three_closed: all3, best_streak: best };
}

export function computeInsights(daily, year) {
  const rows = filterByYear(daily, year);
  const by_dow = DOW_NAMES.map((day, idx) => {
    const l = rows.filter((r) => r.day_of_week === idx);
    return {
      day,
      avg_steps: rnd(avg(l.map((r) => r.steps)), 0),
      avg_cal: rnd(avg(l.map((r) => r.active_energy_cal)), 0),
      avg_sleep_hr: rnd((avg(l.map((r) => r.sleep_total_min)) || 0) / 60, 2),
      workouts: sum(l.map((r) => r.workout_count)),
    };
  });

  const wDays = rows.filter((r) => r.workout_count > 0);
  const rDays = rows.filter((r) => !r.workout_count);
  const pack = (kind, l) => ({
    kind,
    days: l.length,
    avg_steps: rnd(avg(l.map((r) => r.steps)), 0),
    avg_cal: rnd(avg(l.map((r) => r.active_energy_cal)), 0),
    avg_sleep_hr: rnd((avg(l.map((r) => r.sleep_total_min)) || 0) / 60, 2),
    avg_hrv: rnd(avg(l.map((r) => r.hrv_ms)), 1),
    avg_rhr: rnd(avg(l.map((r) => r.resting_hr)), 1),
  });

  const p1 = rows.filter((r) => r.sleep_total_min && r.hrv_ms);
  const p2 = rows.filter((r) => r.steps && r.resting_hr);
  return {
    by_dow,
    workout_vs_rest: [pack("Workout Day", wDays), pack("Rest Day", rDays)],
    correlations: {
      sleep_vs_hrv: pearsonR(p1.map((r) => r.sleep_total_min / 60), p1.map((r) => r.hrv_ms)),
      steps_vs_rhr: pearsonR(p2.map((r) => r.steps), p2.map((r) => r.resting_hr)),
    },
  };
}

// --- Client-Side CSV Export ---
export function downloadCSV(rows, filename) {
  if (!rows.length) return;
  const cols = Object.keys(rows[0]);
  const esc = (v) => {
    if (v === null || v === undefined) return "";
    const s = String(v);
    return s.includes(",") || s.includes('"') || s.includes("\n") ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const csv = [cols.join(","), ...rows.map((r) => cols.map((c) => esc(r[c])).join(","))].join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8;" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 1000);
}

// --- Grounded Context Builder for Gemma 4 (WebGPU or Ollama) ---
export function buildLLMSystemPrompt(daily, workouts, selectedYear) {
  const yearly = computeYearlyBreakdown(daily);
  const recentMonthsMap = new Map();
  for (const r of daily) {
    if (!recentMonthsMap.has(r.month)) recentMonthsMap.set(r.month, []);
    recentMonthsMap.get(r.month).push(r);
  }
  const recentMonths = [...recentMonthsMap.keys()].sort().slice(-12).map((m) => {
    const l = recentMonthsMap.get(m);
    return {
      month: m,
      steps: rnd(avg(l.map((r) => r.steps)), 0),
      cal: rnd(avg(l.map((r) => r.active_energy_cal)), 0),
      sleep_hr: rnd((avg(l.map((r) => r.sleep_total_min)) || 0) / 60, 2),
      rhr: rnd(avg(l.map((r) => r.resting_hr)), 1),
      hrv: rnd(avg(l.map((r) => r.hrv_ms)), 1),
      workouts: sum(l.map((r) => r.workout_count)),
    };
  });
  const ins = computeInsights(daily, selectedYear);
  const wo = computeWorkouts(workouts, selectedYear);
  const topSteps = [...daily].filter((r) => r.steps).sort((a, b) => b.steps - a.steps).slice(0, 5).map((r) => `${r.date}: ${Math.round(r.steps)}`);

  return (
    "You are a private, on-device personal health data analyst powered by Gemma 4. " +
    "Answer concisely using ONLY the user's real Apple Health summary below. Cite specific numbers and trends. Do not make medical diagnoses.\n\n" +
    `Selected Year Filter: ${selectedYear}\n` +
    `Yearly Breakdown: ${JSON.stringify(yearly)}\n` +
    `Last 12 Months: ${JSON.stringify(recentMonths)}\n` +
    `Day of Week: ${JSON.stringify(ins.by_dow)}\n` +
    `Workout vs Rest Days: ${JSON.stringify(ins.workout_vs_rest)}\n` +
    `Correlations: ${JSON.stringify(ins.correlations)}\n` +
    `Workout Types: ${JSON.stringify(wo.by_type.slice(0, 6).map((t) => ({ type: t.workout_type, count: t.count, avg_min: rnd(t.mins / t.count, 1) })))}\n` +
    `Top 5 Step Days: ${topSteps.join(", ")}`
  );
}

// --- Built-in Instant Local Analytics Q&A (Zero Download) ---
export function answerInstantly(question, daily, workouts, selectedYear) {
  if (!daily.length) {
    return { answer: "Drop your Apple Health `export.xml` first — all parsing happens 100% locally in your browser!", suggestions: [] };
  }
  const ql = question.toLowerCase();
  const yearly = computeYearlyBreakdown(daily);
  const years = yearly.map((y) => y.year);
  const mentionedYears = [...question.matchAll(/\b(20\d{2})\b/g)].map((m) => +m[1]).filter((y) => years.includes(y));

  if (/yearly|year by year|summary|overview|recap|all years/.test(ql)) {
    return {
      answer: "Here is your **year-by-year health breakdown** (stored 100% locally in your browser):",
      table: {
        headers: ["Year", "Days", "Steps", "Active Cal", "Sleep", "Resting HR", "HRV", "Workouts"],
        rows: yearly.map((r) => [
          r.year, r.days, (r.avg_steps || 0).toLocaleString(), `${r.avg_active_cal || 0} kcal`,
          `${r.avg_sleep_hr ?? "—"}h`, `${r.avg_resting_hr ?? "—"} bpm`, `${r.avg_hrv_ms ?? "—"} ms`, r.total_workouts,
        ]),
      },
      suggestions: ["Compare my last two years", "Workout days vs rest days", "Best month for workouts"],
    };
  }

  if (/compare| vs |difference/.test(ql) && years.length >= 2) {
    const y1 = mentionedYears.length >= 2 ? Math.min(...mentionedYears) : years[years.length - 2];
    const y2 = mentionedYears.length >= 2 ? Math.max(...mentionedYears) : years[years.length - 1];
    const a = yearly.find((r) => r.year === y1);
    const b = yearly.find((r) => r.year === y2);
    const row = (label, v1, v2, unit = "") => {
      const d = pctDelta(v2, v1);
      return [label, `${v1 ?? "—"}${unit}`, `${v2 ?? "—"}${unit}`, d != null ? `${d > 0 ? "+" : ""}${d}%` : "—"];
    };
    return {
      answer: `Here is your **${y1} vs. ${y2}** comparison:`,
      table: {
        headers: ["Metric", String(y1), String(y2), "Change"],
        rows: [
          row("Avg Steps", a.avg_steps?.toLocaleString(), b.avg_steps?.toLocaleString()),
          row("Active Calories", a.avg_active_cal, b.avg_active_cal, " kcal"),
          row("Avg Sleep", a.avg_sleep_hr, b.avg_sleep_hr, " hrs"),
          row("Resting HR", a.avg_resting_hr, b.avg_resting_hr, " bpm"),
          row("Avg HRV", a.avg_hrv_ms, b.avg_hrv_ms, " ms"),
          row("Workouts", a.total_workouts, b.total_workouts),
        ],
      },
      suggestions: ["Which day of the week am I most active?", "Show my top 10 step days"],
    };
  }

  if (/workout day|rest day/.test(ql)) {
    const ins = computeInsights(daily, selectedYear);
    return {
      answer: `**Workout Days vs. Rest Days** (${selectedYear === "all" ? "All Time" : selectedYear}):`,
      table: {
        headers: ["Type", "Days", "Steps", "Active Cal", "Sleep", "HRV", "Resting HR"],
        rows: ins.workout_vs_rest.map((r) => [
          r.kind, r.days, (r.avg_steps || 0).toLocaleString(), `${r.avg_cal || 0} kcal`,
          `${r.avg_sleep_hr}h`, `${r.avg_hrv} ms`, `${r.avg_rhr} bpm`,
        ]),
      },
      suggestions: ["Give me a yearly breakdown", "Best month for workouts"],
    };
  }

  if (/day of the week|day of week|which day|weekday|weekend/.test(ql)) {
    const ins = computeInsights(daily, selectedYear);
    return {
      answer: `Your **day-of-week activity rhythm** (${selectedYear === "all" ? "All Time" : selectedYear}):`,
      table: {
        headers: ["Day", "Avg Steps", "Active Cal", "Sleep", "Workouts"],
        rows: ins.by_dow.map((r) => [r.day, (r.avg_steps || 0).toLocaleString(), `${r.avg_cal} kcal`, `${r.avg_sleep_hr}h`, r.workouts]),
      },
      suggestions: ["Show my top 10 step days", "Workout days vs rest days"],
    };
  }

  if (/best month|workout/.test(ql)) {
    const wo = computeWorkouts(workouts, selectedYear);
    const topM = [...wo.by_month].sort((a, b) => b.count - a.count).slice(0, 6);
    return {
      answer: topM.length
        ? `Your top workout month was **${topM[0].month}** with **${topM[0].count} workouts**!`
        : "No workouts recorded in this period.",
      table: topM.length ? { headers: ["Month", "Workouts"], rows: topM.map((m) => [m.month, m.count]) } : null,
      suggestions: ["Workout days vs rest days", "Give me a yearly breakdown"],
    };
  }

  if (/top|highest|best|record/.test(ql)) {
    const col = /sleep/.test(ql) ? "sleep_total_min" : /hrv/.test(ql) ? "hrv_ms" : /cal/.test(ql) ? "active_energy_cal" : "steps";
    const meta = METRIC_META[col];
    const scale = meta.scale || 1;
    const rows = filterByYear(daily, selectedYear).filter((r) => r[col] > 0).sort((a, b) => b[col] - a[col]).slice(0, 10);
    return {
      answer: `Your **Top 10 ${meta.label}** days:`,
      table: {
        headers: ["Rank", "Date", meta.label],
        rows: rows.map((r, i) => [`#${i + 1}`, r.date, `${rnd(r[col] * scale, scale < 1 ? 2 : 0).toLocaleString()} ${meta.unit}`]),
      },
      suggestions: ["Give me a yearly breakdown", "Compare my last two years"],
    };
  }

  return {
    answer:
      "In **Instant Engine** mode I answer structured stats, comparisons, and rankings immediately. " +
      "Switch to **Gemma 4 (WebGPU)** or **Ollama (gemma4)** in the chat selector above for full open-ended AI coaching — 100% on-device with zero server storage!",
    suggestions: ["Give me a yearly breakdown", "Compare my last two years", "Workout days vs rest days", "Show my top 10 step days"],
  };
}
