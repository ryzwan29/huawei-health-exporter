#!/usr/bin/env python3
"""Huawei Health export (Privacy Center) -> Postgres. Idempotent (upsert).

pip install psycopg2-binary xlrd
cp .env.example .env   # fill in credentials
python3 huawei_import.py <export_dir>      # --dry-run = parse only

Config is read from .env (cwd, then script folder): PG_DSN or
PGHOST/PGPORT/PGUSER/PGPASSWORD/PGDATABASE. Real env vars take precedence over .env.
"""
import argparse, glob, json, os, re, sys
from datetime import date, datetime, timedelta, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS hw_workouts (
  record_id    text PRIMARY KEY,
  start_time   timestamptz NOT NULL,
  end_time     timestamptz NOT NULL,
  day          date NOT NULL,
  sport_type   int,
  sub_type     int,
  duration_s   int,
  distance_m   int,
  calories     real,
  steps        int,
  avg_hr       int,
  max_hr       int,
  min_hr       int
);
CREATE INDEX IF NOT EXISTS hw_workouts_day_idx ON hw_workouts (day);
CREATE TABLE IF NOT EXISTS hw_workout_hr (
  record_id  text NOT NULL,
  ts         timestamptz NOT NULL,
  bpm        int NOT NULL,
  PRIMARY KEY (record_id, ts)
);
CREATE TABLE IF NOT EXISTS hw_daily (
  day         date PRIMARY KEY,
  steps       int,
  distance_m  int,
  calories    real,
  active_min  int
);
CREATE TABLE IF NOT EXISTS hw_health_daily (
  day           date PRIMARY KEY,
  hr_min        int,
  hr_max        int,
  rest_hr       int,
  stress_mean   int,
  stress_max    int,
  peace         int,
  happy         int,
  unhappy       int,
  emo_total     int,
  exercise_min  int,
  active_hours  int,
  spo2_avg      real
);
CREATE TABLE IF NOT EXISTS hw_sleep (
  record_id   text PRIMARY KEY,
  day         date NOT NULL,
  sleep_start timestamptz NOT NULL,
  sleep_end   timestamptz NOT NULL,
  hours       real,
  score       int,
  efficiency  int,
  avg_hrv     int,
  avg_hr      int,
  avg_br      int
);
CREATE INDEX IF NOT EXISTS hw_sleep_day_idx ON hw_sleep (day);
"""

# sheet "9-user health daily statistics": type -> {json key: column}
HEALTH_MAP = {
    500023: {"minBpm": "hr_min", "maxBpm": "hr_max"},
    500024: {"lastRestBpm": "rest_hr"},
    500026: {"meanScore": "stress_mean", "maxScore": "stress_max"},
    500031: {"peaceCount": "peace", "happyCount": "happy",
             "unHappyCount": "unhappy", "allCount": "emo_total"},
    300002: {"durationUserValueStat": "exercise_min", "activeUserValueStat": "active_hours"},
    400021: {"avgSpO2": "spo2_avg"},
}
HEALTH_COLS = ["hr_min", "hr_max", "rest_hr", "stress_mean", "stress_max", "peace",
               "happy", "unhappy", "emo_total", "exercise_min", "active_hours", "spo2_avg"]


def load_env(path=None):
    for p in [path] if path else [os.path.join(os.getcwd(), ".env"),
                                  os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")]:
        if p and os.path.isfile(p):
            for line in open(p, encoding="utf-8"):
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip("\"'"))
            return p


def tz_of(s):
    m = re.search(r"([+-])(\d{2}):?(\d{2})", str(s or "+0700"))
    if not m:
        return timezone(timedelta(hours=7))
    sign = -1 if m.group(1) == "-" else 1
    return timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def read_workouts(root):
    """-> (workouts, hr_points). HR = tp=h-r in detailData (every ~5 seconds)."""
    rows, hr = [], {}
    for f in glob.glob(os.path.join(root, "**", "motion path detail*.json"), recursive=True):
        for r in json.load(open(f, encoding="utf-8")):
            try:
                s = json.loads(r.get("summaryData") or "{}")
                if not s:
                    continue
                tz = tz_of(r.get("timeZone"))
                st, et, rid = r["startTime"], r["endTime"], r["recordId"]
                rows.append((
                    rid, utc(st), utc(et),
                    datetime.fromtimestamp(st / 1000, tz).date(),
                    s.get("sportType"), r.get("subType"),
                    round((s.get("totalTime") or 0) / 1000),
                    s.get("totalDistance"),
                    (s.get("totalCalories") or 0) / 1000,  # cal -> kcal
                    s.get("totalSteps"),
                    s.get("avgHeartRate"), s.get("maxHeartRate"), s.get("minHeartRate"),
                ))
                for line in (r.get("detailData") or "").split("\n"):
                    if line.startswith("tp=h-r;"):
                        kv = dict(p.split("=", 1) for p in line.strip().strip(";").split(";"))
                        bpm = int(float(kv["v"]))
                        if bpm > 0:
                            hr[(rid, int(kv["k"]))] = bpm
            except (KeyError, ValueError) as e:
                print(f"skip record in {os.path.basename(f)}: {e!r}", file=sys.stderr)
    return rows, [(rid, utc(k), v) for (rid, k), v in hr.items()]


def sheet(root, name):
    import xlrd
    for f in glob.glob(os.path.join(root, "**", "SportsHealth-Data.xls"), recursive=True):
        sh = xlrd.open_workbook(f).sheet_by_name(name)
        for i in range(1, sh.nrows):
            yield sh.row_values(i)


def ymd(s):
    s = str(int(float(s))) if not isinstance(s, str) else s
    return date(int(s[:4]), int(s[4:6]), int(s[6:8]))


def read_daily(root):
    rows = []
    for day_raw, _tz, info in (r[:3] for r in sheet(root, "10-user sport daily statistics")):
        j = json.loads(info)
        rows.append((ymd(day_raw), j.get("steps"), j.get("distance"),
                     (j.get("calorie") or 0) / 1000, j.get("duration")))
    return rows


def read_health_daily(root):
    """Sheet 9 has many snapshots per (day, type): the latest generateTime wins."""
    data = sorted((r[:4] for r in sheet(root, "9-user health daily statistics")),
                  key=lambda r: str(r[0]))
    days = {}
    for gen, info, _tz, typ in data:
        m = HEALTH_MAP.get(int(float(typ)))
        if not m:
            continue
        j = json.loads(info)
        row = days.setdefault(ymd(str(gen)[:8]), {})
        for k, col in m.items():
            v = j.get(k)
            if isinstance(v, (int, float)) and v >= 0:
                row[col] = v
    return [(d, *[r.get(c) for c in HEALTH_COLS]) for d, r in sorted(days.items())]


def read_sleep(root):
    """Sequence 700013 (sleep details). Values 0 / 255 = invalid -> NULL."""
    rows = []
    for f in glob.glob(os.path.join(root, "**", "sample sequence data*.json"), recursive=True):
        for r in json.load(open(f, encoding="utf-8")):
            if r.get("type") != 700013:
                continue
            s = json.loads(r.get("summaryData") or "{}")
            a, b = s.get("fallAsleepTime"), s.get("wakeupTime")
            if not a or not b or b <= a:
                continue
            pos = lambda v: v if isinstance(v, (int, float)) and v > 0 else None
            eff = s.get("sleepEfficiency")
            rows.append((
                r["recordId"], datetime.fromtimestamp(b, tz_of(r.get("timeZone"))).date(),
                utc(a * 1000), utc(b * 1000), round((b - a) / 3600, 2),
                pos(s.get("sleepScore")),
                eff if isinstance(eff, (int, float)) and 0 < eff <= 100 else None,
                pos(s.get("avgHrv")), pos(s.get("avgHeartrate")), pos(s.get("avgBreathrate")),
            ))
    return rows


def upsert(cur, table, rows, key, page_size=2000):
    from psycopg2.extras import execute_values
    cols = {
        "hw_workouts": "record_id,start_time,end_time,day,sport_type,sub_type,duration_s,distance_m,calories,steps,avg_hr,max_hr,min_hr",
        "hw_daily": "day,steps,distance_m,calories,active_min",
        "hw_health_daily": "day," + ",".join(HEALTH_COLS),
        "hw_sleep": "record_id,day,sleep_start,sleep_end,hours,score,efficiency,avg_hrv,avg_hr,avg_br",
        "hw_workout_hr": "record_id,ts,bpm",
    }[table]
    names = cols.split(",")
    upd = ",".join(f"{c}=EXCLUDED.{c}" for c in names if c not in key.split(","))
    execute_values(cur, f"INSERT INTO {table} ({cols}) VALUES %s ON CONFLICT ({key}) DO UPDATE SET {upd}",
                   rows, page_size=page_size)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("export_dir")
    ap.add_argument("--env", help="path to .env (default: ./.env or next to the script)")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    load_env(a.env)

    w, hr = read_workouts(a.export_dir)
    d, hd, sl = read_daily(a.export_dir), read_health_daily(a.export_dir), read_sleep(a.export_dir)
    print(f"parsed: {len(w)} workouts, {len(hr)} workout-HR pts, {len(d)} daily, "
          f"{len(hd)} health-daily, {len(sl)} sleep")
    if a.dry_run:
        return
    dsn = os.environ.get("PG_DSN", "")
    if not dsn and not os.environ.get("PGHOST"):
        sys.exit("set PG_DSN or PGHOST/PGUSER/PGPASSWORD/PGDATABASE in .env")

    import psycopg2
    with psycopg2.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(SCHEMA)
        upsert(cur, "hw_workouts", w, "record_id")
        upsert(cur, "hw_workout_hr", hr, "record_id,ts", 5000)
        upsert(cur, "hw_daily", d, "day")
        upsert(cur, "hw_health_daily", hd, "day")
        upsert(cur, "hw_sleep", sl, "record_id")
    print("done")


if __name__ == "__main__":
    main()