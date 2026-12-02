# Huawei Health Exporter

Turn your Huawei Health data export into a personal health dashboard.

Huawei lets you request a copy of your own data from the [Huawei Privacy Center](https://privacy.consumer.huawei.com/). The export is a pile of JSON files and an Excel sheet, which is hard to do anything useful with. This project parses that export, loads it into PostgreSQL, and ships a ready-made Grafana dashboard on top of it.

```
Huawei Privacy Center export (JSON + XLS)
        │
        ▼
   import.py  (parse + idempotent upsert)
        │
        ▼
   PostgreSQL  (hw_* tables)
        │
        ▼
   Grafana  (dashboard.yml)
```

## What you get

- **Workouts**: start/end time, duration, distance, calories, steps, avg/max/min heart rate, plus the heart-rate series for each workout (about one point every 5 seconds)
- **Daily activity**: steps, distance, calories, active minutes
- **Daily health stats**: min/max/resting heart rate, stress score, emotion detections, exercise minutes, active hours, SpO2
- **Sleep**: duration, sleep score, efficiency, HRV, heart rate and breathing rate during sleep
- **Grafana dashboard** ("Huawei Band 10") with a workout heatmap, step/exercise trends, heart rate, stress, sleep panels and a per-workout drill-down

Your data stays on your own machine. Nothing is sent to any third-party service.

## Requirements

- Python 3.8+
- PostgreSQL (any recent version)
- Grafana 10+ with the [Calendar Heatmap](https://grafana.com/grafana/plugins/tim012432-calendarheatmap-panel/) panel plugin (`tim012432-calendarheatmap-panel`)
- A Huawei ID that has Huawei Health data

## 1. Request your data from Huawei

1. Go to <https://privacy.consumer.huawei.com/> and sign in with your HUAWEI ID.
2. Open **Privacy Centre → Request Your Data**.
3. Select the **Health** data category (Huawei Health: workouts, heart rate, sleep, etc.) and submit the request.
4. Huawei verifies your identity first, then prepares the data. This can take a while, so wait for the notification that your copy is ready.
5. Download the archive from the Privacy Centre and extract it somewhere.

Notes:

- The exact menu names and which data categories are available vary by country/region and may change over time.
- Huawei only lets you add more data to a request after the current one has completed.
- Each HUAWEI ID needs its own request.

After extracting, you should find files like these (folder names may differ):

```
<export_dir>/
├── ... motion path detail*.json         # workouts + heart rate series
├── ... sample sequence data*.json       # sleep (type 700013)
└── ... SportsHealth-Data.xls            # daily activity and daily health statistics
```

The importer searches `<export_dir>` recursively, so you do not need to move the files around.

## 2. Set up the Python environment

```bash
git clone https://github.com/ryzwan29/huawei-health-exporter huawei-health-exporter
cd huawei-health-exporter

python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

pip install -r requirements.txt
```

## 3. Set up PostgreSQL

Create a database and a user (adjust names and password to your liking):

```sql
CREATE USER health WITH PASSWORD 'changeme';
CREATE DATABASE health OWNER health;
```

You do not need to create tables by hand. `import.py` creates them automatically on the first run.

## 4. Configure `.env`

```bash
cp .env.example .env
```

Edit `.env` with your PostgreSQL credentials:

```ini
PGHOST=127.0.0.1
PGPORT=5432
PGUSER=health
PGPASSWORD=changeme
PGDATABASE=health
```

Alternatively, set a single `PG_DSN` (for example `postgresql://health:changeme@127.0.0.1:5432/health`). Real environment variables take priority over values in `.env`. The script looks for `.env` in the current directory first, then next to the script, or you can pass `--env /path/to/.env`.

## 5. Run the import

```bash
python3 import.py <location data>
```

For example:

```bash
python3 import.py ~/Downloads/huawei-export
```

Use `--dry-run` first if you only want to check that the export parses correctly, without touching the database:

```bash
python3 import.py ~/Downloads/huawei-export --dry-run
# parsed: 120 workouts, 85000 workout-HR pts, 400 daily, 400 health-daily, 380 sleep
```

The import is **idempotent**: it upserts on primary keys, so you can re-run it with a newer export at any time without creating duplicates.

### Database tables

| Table | Primary key | Contents |
|---|---|---|
| `hw_workouts` | `record_id` | One row per workout |
| `hw_workout_hr` | `record_id, ts` | Heart-rate samples within a workout |
| `hw_daily` | `day` | Daily steps, distance, calories, active minutes |
| `hw_health_daily` | `day` | Daily heart rate, stress, emotion, SpO2, etc. |
| `hw_sleep` | `record_id` | One row per sleep session |

## 6. Visualize in Grafana

1. Install the Calendar Heatmap plugin:
   ```bash
   grafana-cli plugins install tim012432-calendarheatmap-panel
   ```
   Then restart Grafana.
2. Add a **PostgreSQL** data source pointing to the same database you imported into.
3. Go to **Dashboards → New → Import**, upload `dashboard.yml` (the content is Grafana dashboard JSON), and pick your PostgreSQL data source when prompted.

The dashboard uses the `Asia/Jakarta` timezone by default. Change the dashboard timezone and the `AT TIME ZONE 'Asia/Jakarta'` expressions in the queries if you live elsewhere.

## Troubleshooting

- **`parsed: 0 workouts ...`**: the path is wrong or the export does not contain the expected files. Check that `motion path detail*.json`, `sample sequence data*.json` and `SportsHealth-Data.xls` exist somewhere under the folder you passed.
- **`isi PG_DSN atau PGHOST/...`**: the script found no database settings. Check that `.env` exists and is in the folder you run the command from.
- **`xlrd` errors on the spreadsheet**: use the pinned `xlrd` from `requirements.txt`. The Huawei sheet is the old `.xls` format, which `xlrd` 2.x still supports (it only dropped `.xlsx`).
- **Heatmap panel shows "plugin not found"**: install the Calendar Heatmap plugin and restart Grafana.

## Privacy

Health data is sensitive. Keep your export, your `.env` file and your database private, and do not commit any of them to a public repository.