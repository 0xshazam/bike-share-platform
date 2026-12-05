# CitiScope — Bike Share Platform

A live operations dashboard built for the Artefact Data Engineering Hackathon.
Python + PostgreSQL 15 + plain HTML/CSS/JavaScript.

## Start the demo

With Docker Desktop running and the one-time setup below completed:

```bash
docker compose up -d --wait
```

Open **[localhost:8000](http://localhost:8000)**.

This starts the app and database, waits for container health checks, and launches
the pipeline automatically. Saved history is reused. Allow about a minute for
new live observations; **Pipeline activity** shows progress and errors.
Internet access is needed for fresh API data and any missing GCS history.

<details>
<summary><strong>First-time setup on another computer</strong></summary>

1. Clone this repository and open a terminal in its folder.
2. Copy the example configuration **only if .env does not exist**:

   ```bash
   cp .env.example .env
   ```

3. Set `DB_PASSWORD` in `.env`. Keep the existing credentials if reusing a database volume.
4. Put the authorized team GCS key at `secrets/gcs-key.json`, or set
   `GOOGLE_APPLICATION_CREDENTIALS` in `.env` to its existing path.
5. Run the startup command above. Use Docker Desktop with Linux containers.

The first initialization downloads history and loads the configured sample,
so it can take several minutes. No local Python or Node installation is required.
The public Docker Hub image contains software; each computer runs its own dashboard.

</details>

## How it works

```text
GBFS live API + GCS trip archives + Open-Meteo weather
                         |
              Python collection and loading
                         |
       PostgreSQL: Bronze → Silver + quarantine → Gold
                         |
               Python API → Web dashboard
```

- **app:** serves the dashboard and runs separate live and batch workers.
- **db:** PostgreSQL, with a persistent `pgdata` volume.
- **data/:** retained original files for replay; excluded from Git and the image.
- **Credentials:** local configuration and a read-only GCS key mount.

Files commit with loading checkpoints. Restarting skips completed loads.
Live processing continues independently of historical batch jobs.

## What to demonstrate

| Screen | What it shows |
|---|---|
| Overview | Data coverage, source status and operational KPIs |
| Live station board | Bikes, docks, station states and observation freshness |
| Demand & weather | Departure patterns, routes and wet/dry comparisons |
| Lost-trip estimate | Historical demand × observed empty time; a heuristic |
| Usage over time | Loaded monthly totals, bike types and member/casual mix |
| Platform health | Database, collector, freshness, processing lag and failures |
| How it works | Browser → Python API → PostgreSQL explanation |

Default history is **one of four April 2026 CSV parts**, not a complete month.
Weather comparisons show associations. Lost trips are estimates.
One partial month does not establish a trend.

## Stop, inspect or update

```bash
docker compose stop             # Preserve containers, database and source files
docker compose logs -f app      # Follow pipeline logs
docker compose up -d --build --wait  # Run local code changes
```

To update from Docker Hub: `docker compose pull app`, then run the demo command.
Keep `pgdata` and `data/` to preserve work. Keep Docker Desktop running for the demo.

## CI/CD and health

One workflow: `.github/workflows/ci.yml`.
Pull requests run tests against PostgreSQL, validate JavaScript/Compose and build
the image. Pushes to **main** also publish the checked image to
**[iamyasser/bike-share-platform](https://hub.docker.com/r/iamyasser/bike-share-platform)**,
tagged `app` and `latest`. Publishing needs the GitHub Actions secret
`DOCKERHUB_TOKEN`. Remote cloud deployment is future work.

Health endpoints: `/api/health` (HTTP liveness), `/api/ready` (database/schema),
and `/metrics` (Prometheus-format metrics). Alerts appear in Platform health.

**Team:** Yasser — platform integration, dashboard and DevOps.
Yassine — data model and analytical rules.
