/**
 * Streaming Apple Health export.xml & export.zip Web Worker
 * ---------------------------------------------------------
 * Parses 500MB–2GB+ export.xml OR Apple Health export.zip files 100% locally
 * in the browser using native DecompressionStream("deflate-raw") + streaming chunks.
 * Zero external libraries. Zero data ever uploaded to any server.
 */

const SUM_METRICS = {
  HKQuantityTypeIdentifierStepCount: "steps",
  HKQuantityTypeIdentifierDistanceWalkingRunning: "distance_mi",
  HKQuantityTypeIdentifierActiveEnergyBurned: "active_energy_cal",
  HKQuantityTypeIdentifierBasalEnergyBurned: "basal_energy_cal",
  HKQuantityTypeIdentifierAppleExerciseTime: "exercise_min",
  HKQuantityTypeIdentifierAppleStandTime: "stand_min",
  HKQuantityTypeIdentifierFlightsClimbed: "flights_climbed",
  HKQuantityTypeIdentifierTimeInDaylight: "daylight_min",
};

const AVG_METRICS = {
  HKQuantityTypeIdentifierHeartRate: "heart_rate",
  HKQuantityTypeIdentifierRestingHeartRate: "resting_hr",
  HKQuantityTypeIdentifierWalkingHeartRateAverage: "walking_hr",
  HKQuantityTypeIdentifierHeartRateVariabilitySDNN: "hrv_ms",
  HKQuantityTypeIdentifierRespiratoryRate: "respiratory_rate",
  HKQuantityTypeIdentifierVO2Max: "vo2_max",
  HKQuantityTypeIdentifierBodyMass: "body_mass_lb",
  HKQuantityTypeIdentifierWalkingSpeed: "walking_speed_mph",
  HKQuantityTypeIdentifierWalkingStepLength: "walking_step_length_in",
  HKQuantityTypeIdentifierWalkingAsymmetryPercentage: "walking_asymmetry_pct",
  HKQuantityTypeIdentifierEnvironmentalAudioExposure: "env_audio_db",
  HKQuantityTypeIdentifierHeadphoneAudioExposure: "headphone_audio_db",
};

const SLEEP_MAP = {
  HKCategoryValueSleepAnalysisAsleepCore: "sleep_core_min",
  HKCategoryValueSleepAnalysisAsleepDeep: "sleep_deep_min",
  HKCategoryValueSleepAnalysisAsleepREM: "sleep_rem_min",
  HKCategoryValueSleepAnalysisAsleepUnspecified: "sleep_unspecified_min",
  HKCategoryValueSleepAnalysisAwake: "sleep_awake_min",
};

function getAttr(tag, name) {
  const needle = name + '="';
  const idx = tag.indexOf(needle);
  if (idx === -1) return "";
  const start = idx + needle.length;
  const end = tag.indexOf('"', start);
  return end === -1 ? "" : tag.slice(start, end);
}

function parseTsFast(s) {
  return Date.UTC(
    +s.slice(0, 4), +s.slice(5, 7) - 1, +s.slice(8, 10),
    +s.slice(11, 13), +s.slice(14, 16), +s.slice(17, 19)
  );
}

function addOneDay(dateStr) {
  const dt = new Date(dateStr + "T12:00:00Z");
  dt.setUTCDate(dt.getUTCDate() + 1);
  return dt.toISOString().slice(0, 10);
}

function mergeIntervalsMin(intervals) {
  if (!intervals || !intervals.length) return 0;
  intervals.sort((a, b) => a[0] - b[0]);
  let totalMs = 0;
  let [curS, curE] = intervals[0];
  for (let i = 1; i < intervals.length; i++) {
    const [s, e] = intervals[i];
    if (s <= curE) {
      if (e > curE) curE = e;
    } else {
      totalMs += curE - curS;
      curS = s;
      curE = e;
    }
  }
  totalMs += curE - curS;
  return totalMs / 60000;
}

/**
 * Locate export.xml inside an Apple Health export.zip by reading only the
 * ZIP Central Directory (zero full-file memory allocation) and return a
 * ReadableStream<Uint8Array> of the uncompressed export.xml bytes + total size.
 */
async function openExportXmlFromZip(file) {
  const tailSize = Math.min(file.size, 65557); // max EOCD + comment
  const tailBuf = new Uint8Array(await file.slice(file.size - tailSize, file.size).arrayBuffer());
  const tailView = new DataView(tailBuf.buffer);

  // Find End of Central Directory signature 0x06054b50 from end
  let eocdPos = -1;
  for (let i = tailBuf.length - 22; i >= 0; i--) {
    if (tailView.getUint32(i, true) === 0x06054b50) {
      eocdPos = i;
      break;
    }
  }
  if (eocdPos === -1) throw new Error("Invalid ZIP file (End of Central Directory not found).");

  let cdSize = tailView.getUint32(eocdPos + 12, true);
  let cdOffset = tailView.getUint32(eocdPos + 16, true);

  // Support ZIP64 EOCD locator (0x07064b50) if values are 0xFFFFFFFF
  if (cdOffset === 0xffffffff || cdSize === 0xffffffff) {
    const locPos = eocdPos - 20;
    if (locPos >= 0 && tailView.getUint32(locPos, true) === 0x07064b50) {
      const z64Off = Number(tailView.getBigUint64(locPos + 8, true));
      const z64Buf = new DataView(await file.slice(z64Off, z64Off + 56).arrayBuffer());
      if (z64Buf.getUint32(0, true) === 0x06064b50) {
        cdSize = Number(z64Buf.getBigUint64(40, true));
        cdOffset = Number(z64Buf.getBigUint64(48, true));
      }
    }
  }

  const cdBuf = new Uint8Array(await file.slice(cdOffset, cdOffset + cdSize).arrayBuffer());
  const cdView = new DataView(cdBuf.buffer);
  const td = new TextDecoder("utf-8");

  let pos = 0;
  let match = null;
  while (pos + 46 <= cdBuf.length) {
    if (cdView.getUint32(pos, true) !== 0x02014b50) break;
    const method = cdView.getUint16(pos + 10, true);
    let compSize = cdView.getUint32(pos + 20, true);
    let uncompSize = cdView.getUint32(pos + 24, true);
    const nameLen = cdView.getUint16(pos + 28, true);
    const extraLen = cdView.getUint16(pos + 30, true);
    const commentLen = cdView.getUint16(pos + 32, true);
    let localOff = cdView.getUint32(pos + 42, true);

    const name = td.decode(cdBuf.subarray(pos + 46, pos + 46 + nameLen));

    // Check ZIP64 extra field (0x0001) if needed
    if (compSize === 0xffffffff || uncompSize === 0xffffffff || localOff === 0xffffffff) {
      let ep = pos + 46 + nameLen;
      const eEnd = ep + extraLen;
      while (ep + 4 <= eEnd) {
        const hdrId = cdView.getUint16(ep, true);
        const dataLen = cdView.getUint16(ep + 2, true);
        if (hdrId === 0x0001) {
          let zp = ep + 4;
          if (uncompSize === 0xffffffff) { uncompSize = Number(cdView.getBigUint64(zp, true)); zp += 8; }
          if (compSize === 0xffffffff) { compSize = Number(cdView.getBigUint64(zp, true)); zp += 8; }
          if (localOff === 0xffffffff) { localOff = Number(cdView.getBigUint64(zp, true)); zp += 8; }
          break;
        }
        ep += 4 + dataLen;
      }
    }

    const lower = name.toLowerCase();
    if ((lower === "export.xml" || lower.endsWith("/export.xml")) && !lower.includes("__macosx")) {
      match = { name, method, compSize, uncompSize, localOff };
      break;
    }
    pos += 46 + nameLen + extraLen + commentLen;
  }

  if (!match) {
    throw new Error("Could not find export.xml inside this ZIP archive. Make sure it's an Apple Health export.zip.");
  }

  // Read Local File Header to get exact compressed data offset
  const lfhBuf = new DataView(await file.slice(match.localOff, match.localOff + 30).arrayBuffer());
  if (lfhBuf.getUint32(0, true) !== 0x04034b50) {
    throw new Error("Invalid ZIP Local File Header.");
  }
  const lNameLen = lfhBuf.getUint16(26, true);
  const lExtraLen = lfhBuf.getUint16(28, true);
  const dataStart = match.localOff + 30 + lNameLen + lExtraLen;
  const rawSlice = file.slice(dataStart, dataStart + match.compSize);

  let stream;
  if (match.method === 0) {
    stream = rawSlice.stream();
  } else if (match.method === 8) {
    if (typeof DecompressionStream === "undefined") {
      throw new Error("Your browser does not support native ZIP decompression (DecompressionStream). Please unzip and drop export.xml directly.");
    }
    stream = rawSlice.stream().pipeThrough(new DecompressionStream("deflate-raw"));
  } else {
    throw new Error(`Unsupported ZIP compression method (${match.method}). Please unzip and drop export.xml directly.`);
  }

  return { stream, totalBytes: match.uncompSize || file.size, entryName: match.name };
}

self.onmessage = async (e) => {
  try {
    const { file } = e.data;
    const t0 = performance.now();

    // Detect ZIP by magic bytes PK\x03\x04 or .zip extension
    const headBytes = new Uint8Array(await file.slice(0, 4).arrayBuffer());
    const isZip =
      (headBytes[0] === 0x50 && headBytes[1] === 0x4b && headBytes[2] === 0x03 && headBytes[3] === 0x04) ||
      file.name.toLowerCase().endsWith(".zip");

    let xmlStream;
    let expectedBytes;
    if (isZip) {
      self.postMessage({ type: "progress", pct: 2, message: `Inspecting ${file.name} for export.xml...` });
      const opened = await openExportXmlFromZip(file);
      xmlStream = opened.stream;
      expectedBytes = opened.totalBytes;
      self.postMessage({
        type: "progress",
        pct: 4,
        message: `Streaming & decompressing ${opened.entryName} (${(expectedBytes / 1e6) | 0} MB) locally...`,
      });
    } else {
      xmlStream = file.stream();
      expectedBytes = file.size;
    }

    const sumBySource = Object.create(null);
    const avgAcc = Object.create(null);
    const sleepInt = Object.create(null);
    const actSummaries = Object.create(null);
    const workouts = [];

    let exportDate = null;
    let totalRecords = 0;
    let dateMin = null;
    let dateMax = null;
    let currentWorkout = null;

    const decoder = new TextDecoder("utf-8");
    const reader = xmlStream.getReader();
    let bytesRead = 0;
    let leftover = "";
    let lastProgress = 0;

    function processBlock(block) {
      let pos = 0;
      const len = block.length;
      while (pos < len) {
        const nl = block.indexOf("\n", pos);
        const end = nl === -1 ? len : nl;
        const line = block.slice(pos, end).trim();
        pos = nl === -1 ? len : nl + 1;
        if (!line || line[0] !== "<") continue;

        if (line.startsWith("<Record ")) {
          totalRecords++;
          const rtype = getAttr(line, "type");
          const sdate = getAttr(line, "startDate");
          if (sdate.length < 10) continue;
          const day = sdate.slice(0, 10);
          if (!dateMin || day < dateMin) dateMin = day;
          if (!dateMax || day > dateMax) dateMax = day;

          const sumCol = SUM_METRICS[rtype];
          if (sumCol) {
            const v = parseFloat(getAttr(line, "value"));
            if (!Number.isNaN(v)) {
              const src = getAttr(line, "sourceName");
              const idx = src.toLowerCase().includes("watch") ? 1 : 0;
              const dObj = sumBySource[day] || (sumBySource[day] = Object.create(null));
              const pair = dObj[sumCol] || (dObj[sumCol] = [0, 0]);
              pair[idx] += v;
            }
            continue;
          }

          const avgCol = AVG_METRICS[rtype];
          if (avgCol) {
            const v = parseFloat(getAttr(line, "value"));
            if (!Number.isNaN(v)) {
              const dObj = avgAcc[day] || (avgAcc[day] = Object.create(null));
              const acc = dObj[avgCol] || (dObj[avgCol] = [0, 0, Infinity, -Infinity]);
              acc[0] += v;
              acc[1] += 1;
              if (v < acc[2]) acc[2] = v;
              if (v > acc[3]) acc[3] = v;
            }
            continue;
          }

          if (rtype === "HKCategoryTypeIdentifierSleepAnalysis") {
            const stage = SLEEP_MAP[getAttr(line, "value")];
            if (stage) {
              const edate = getAttr(line, "endDate");
              if (sdate.length >= 19 && edate.length >= 19) {
                const tsS = parseTsFast(sdate);
                const tsE = parseTsFast(edate);
                if (tsE > tsS) {
                  const hour = +sdate.slice(11, 13);
                  const wakeDay = hour >= 18 ? addOneDay(day) : day;
                  const dObj = sleepInt[wakeDay] || (sleepInt[wakeDay] = Object.create(null));
                  (dObj[stage] || (dObj[stage] = [])).push([tsS, tsE]);
                }
              }
            }
          }
        } else if (line.startsWith("<ActivitySummary ")) {
          const d = getAttr(line, "dateComponents");
          if (d.length === 10 && !d.startsWith("1969")) {
            const num = (k) => {
              const v = parseFloat(getAttr(line, k));
              return Number.isNaN(v) ? null : v;
            };
            actSummaries[d] = {
              active_energy_cal: num("activeEnergyBurned"),
              active_energy_goal: num("activeEnergyBurnedGoal"),
              exercise_min: num("appleExerciseTime"),
              exercise_goal: num("appleExerciseTimeGoal"),
              stand_hours: num("appleStandHours"),
              stand_hours_goal: num("appleStandHoursGoal"),
            };
          }
        } else if (line.startsWith("<Workout ")) {
          const sdate = getAttr(line, "startDate");
          const edate = getAttr(line, "endDate");
          const rawType = getAttr(line, "workoutActivityType");
          const wtype = rawType.startsWith("HKWorkoutActivityType") ? rawType.slice(21) : rawType || "Other";
          let dur = parseFloat(getAttr(line, "duration"));
          if (Number.isNaN(dur)) dur = null;
          else if (getAttr(line, "durationUnit") === "s") dur /= 60;
          let cal = parseFloat(getAttr(line, "totalEnergyBurned"));
          if (Number.isNaN(cal)) cal = null;
          let dist = parseFloat(getAttr(line, "totalDistance"));
          if (Number.isNaN(dist)) dist = null;
          else if (getAttr(line, "totalDistanceUnit") === "km") dist *= 0.621371;

          currentWorkout = {
            id: `${sdate.slice(0, 19)}|${wtype}`,
            date: sdate.slice(0, 10),
            year: +sdate.slice(0, 4),
            month: sdate.slice(0, 7),
            start_time: sdate.slice(0, 19),
            end_time: edate.slice(0, 19),
            workout_type: wtype,
            duration_min: dur,
            active_energy_cal: cal,
            basal_energy_cal: null,
            distance_mi: dist,
            hr_avg: null,
            hr_min: null,
            hr_max: null,
            source_name: getAttr(line, "sourceName"),
          };
          if (line.endsWith("/>")) {
            if (currentWorkout.date) workouts.push(currentWorkout);
            currentWorkout = null;
          }
        } else if (line.startsWith("<WorkoutStatistics ") && currentWorkout) {
          const st = getAttr(line, "type");
          if (st === "HKQuantityTypeIdentifierActiveEnergyBurned") {
            const v = parseFloat(getAttr(line, "sum"));
            if (!Number.isNaN(v)) currentWorkout.active_energy_cal = v;
          } else if (st === "HKQuantityTypeIdentifierBasalEnergyBurned") {
            const v = parseFloat(getAttr(line, "sum"));
            if (!Number.isNaN(v)) currentWorkout.basal_energy_cal = v;
          } else if (st === "HKQuantityTypeIdentifierDistanceWalkingRunning") {
            let v = parseFloat(getAttr(line, "sum"));
            if (!Number.isNaN(v)) {
              if (getAttr(line, "unit") === "km") v *= 0.621371;
              currentWorkout.distance_mi = v;
            }
          } else if (st === "HKQuantityTypeIdentifierHeartRate") {
            const avg = parseFloat(getAttr(line, "average"));
            const mn = parseFloat(getAttr(line, "minimum"));
            const mx = parseFloat(getAttr(line, "maximum"));
            if (!Number.isNaN(avg)) currentWorkout.hr_avg = avg;
            if (!Number.isNaN(mn)) currentWorkout.hr_min = mn;
            if (!Number.isNaN(mx)) currentWorkout.hr_max = mx;
          }
        } else if (line.startsWith("</Workout>") && currentWorkout) {
          if (currentWorkout.date) workouts.push(currentWorkout);
          currentWorkout = null;
        } else if (line.startsWith("<ExportDate ")) {
          exportDate = getAttr(line, "value");
        }
      }
    }

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      bytesRead += value.byteLength;
      const text = leftover + decoder.decode(value, { stream: true });
      const lastNl = text.lastIndexOf("\n");
      if (lastNl !== -1) {
        processBlock(text.slice(0, lastNl));
        leftover = text.slice(lastNl + 1);
      } else {
        leftover = text;
      }

      const pct = expectedBytes > 0 ? Math.min(92, Math.round((bytesRead / expectedBytes) * 92)) : 50;
      if (pct >= lastProgress + 2) {
        lastProgress = pct;
        self.postMessage({
          type: "progress",
          pct,
          message: `Parsing locally (${(bytesRead / 1e6) | 0} / ${(expectedBytes / 1e6) | 0} MB · ${totalRecords.toLocaleString()} records)...`,
        });
      }
    }
    const tail = leftover + decoder.decode();
    if (tail) processBlock(tail);

    self.postMessage({ type: "progress", pct: 95, message: "Building daily summaries..." });

    const woByDay = Object.create(null);
    for (const w of workouts) {
      const acc = woByDay[w.date] || (woByDay[w.date] = [0, 0, 0]);
      acc[0] += 1;
      acc[1] += w.duration_min || 0;
      acc[2] += w.active_energy_cal || 0;
    }

    const allDates = [...new Set([
      ...Object.keys(sumBySource),
      ...Object.keys(avgAcc),
      ...Object.keys(sleepInt),
      ...Object.keys(actSummaries),
      ...Object.keys(woByDay),
    ])].sort();

    const round = (v, d = 1) => (v === null || v === undefined ? null : Math.round(v * 10 ** d) / 10 ** d);

    const dailyRows = [];
    for (const d of allDates) {
      if (d.length !== 10) continue;
      const dt = new Date(d + "T12:00:00Z");
      if (Number.isNaN(dt.getTime())) continue;
      const dow = (dt.getUTCDay() + 6) % 7;

      const sDay = sumBySource[d] || {};
      const aDay = avgAcc[d] || {};
      const slDay = sleepInt[d] || {};
      const asDay = actSummaries[d] || {};
      const wDay = woByDay[d] || [0, 0, 0];

      const getSum = (col) => {
        const p = sDay[col];
        if (!p) return null;
        const val = p[1] > 0 ? p[1] : p[0];
        return val > 0 ? round(val, 2) : null;
      };
      const getAvg = (col) => {
        const a = aDay[col];
        return a && a[1] ? round(a[0] / a[1], 2) : null;
      };

      const hrA = aDay.heart_rate;
      const activeCal = asDay.active_energy_cal ?? getSum("active_energy_cal");
      const exMin = asDay.exercise_min ?? getSum("exercise_min");

      const sCore = slDay.sleep_core_min ? round(mergeIntervalsMin(slDay.sleep_core_min), 1) : null;
      const sDeep = slDay.sleep_deep_min ? round(mergeIntervalsMin(slDay.sleep_deep_min), 1) : null;
      const sRem = slDay.sleep_rem_min ? round(mergeIntervalsMin(slDay.sleep_rem_min), 1) : null;
      const sUnsp = slDay.sleep_unspecified_min ? round(mergeIntervalsMin(slDay.sleep_unspecified_min), 1) : null;
      const sAwake = slDay.sleep_awake_min ? round(mergeIntervalsMin(slDay.sleep_awake_min), 1) : null;

      const asleepAll = [
        ...(slDay.sleep_core_min || []),
        ...(slDay.sleep_deep_min || []),
        ...(slDay.sleep_rem_min || []),
        ...(slDay.sleep_unspecified_min || []),
      ];
      const sTotal = asleepAll.length ? round(mergeIntervalsMin(asleepAll), 1) : null;

      dailyRows.push({
        date: d,
        year: +d.slice(0, 4),
        month: d.slice(0, 7),
        day_of_week: dow,
        steps: getSum("steps"),
        distance_mi: getSum("distance_mi"),
        active_energy_cal: activeCal !== null ? round(activeCal, 1) : null,
        active_energy_goal: asDay.active_energy_goal ?? null,
        basal_energy_cal: getSum("basal_energy_cal"),
        exercise_min: exMin !== null ? round(exMin, 1) : null,
        exercise_goal: asDay.exercise_goal ?? null,
        stand_hours: asDay.stand_hours ?? null,
        stand_hours_goal: asDay.stand_hours_goal ?? null,
        stand_min: getSum("stand_min"),
        flights_climbed: getSum("flights_climbed"),
        daylight_min: getSum("daylight_min"),
        hr_avg: hrA && hrA[1] ? round(hrA[0] / hrA[1], 1) : null,
        hr_min: hrA && hrA[1] ? round(hrA[2], 1) : null,
        hr_max: hrA && hrA[1] ? round(hrA[3], 1) : null,
        resting_hr: getAvg("resting_hr"),
        walking_hr: getAvg("walking_hr"),
        hrv_ms: getAvg("hrv_ms"),
        respiratory_rate: getAvg("respiratory_rate"),
        vo2_max: getAvg("vo2_max"),
        body_mass_lb: getAvg("body_mass_lb"),
        walking_speed_mph: getAvg("walking_speed_mph"),
        walking_step_length_in: getAvg("walking_step_length_in"),
        walking_asymmetry_pct: getAvg("walking_asymmetry_pct"),
        env_audio_db: getAvg("env_audio_db"),
        headphone_audio_db: getAvg("headphone_audio_db"),
        sleep_total_min: sTotal,
        sleep_core_min: sCore,
        sleep_deep_min: sDeep,
        sleep_rem_min: sRem,
        sleep_unspecified_min: sUnsp,
        sleep_awake_min: sAwake,
        workout_count: wDay[0],
        workout_duration_min: round(wDay[1], 1),
        workout_calories: round(wDay[2], 1),
      });
    }

    const elapsedSec = round((performance.now() - t0) / 1000, 2);
    self.postMessage({
      type: "done",
      dailyRows,
      workouts,
      meta: {
        imported_at: new Date().toISOString().slice(0, 19).replace("T", " "),
        source_file: file.name,
        export_date: exportDate,
        date_min: dateMin,
        date_max: dateMax,
        total_records: totalRecords,
        total_workouts: workouts.length,
        total_days: dailyRows.length,
        parse_seconds: elapsedSec,
      },
    });
  } catch (err) {
    self.postMessage({ type: "error", message: err?.message || String(err) });
  }
};
