<p align="center"><img src="docs/assets/readme/navy-banner.png" width="960" alt="ClearSpend — Personal finance dashboard" /></p>

<p align="center">ClearSpend is a single-user dashboard for turning card statements and income records into a private, searchable view of household finances.</p>

<p align="center">
  <a href="https://github.com/Ofekgamliel/clearspend-dashboard/actions/workflows/ci.yml"><img src="https://github.com/Ofekgamliel/clearspend-dashboard/actions/workflows/ci.yml/badge.svg?branch=main" alt="Main branch CI status" /></a>
  <img src="https://img.shields.io/badge/Vue-3-42b883" alt="Vue 3" />
  <img src="https://img.shields.io/badge/Python-3.10%2B-3776ab" alt="Python 3.10%2B" />
  <img src="https://img.shields.io/badge/PostgreSQL-Supabase-4169e1" alt="PostgreSQL Supabase" />
</p>

<p align="center"><a href="docs/assets/readme/dashboard-full-navy.png"><img src="docs/assets/readme/dashboard-scroll-navy.gif" alt="Animated scrolling preview of ClearSpend in Navy &amp; Coral" width="960" /></a></p>
<p align="center"><sub>Navy &amp; Coral · Illustrative sample data · Click for full-size view</sub></p>

<details>
<summary>View full dashboard</summary>
<p align="center"><img src="docs/assets/readme/dashboard-full-navy.png" alt="Full ClearSpend dashboard preview" width="960" /></p>
</details>

## What it does

**Import and review statements**

- Import card statements and monthly household income from supported files.
- Review statement coverage, duplicates, pending charges, and reconciliation
  before importing. Each approved import creates a verified encrypted backup.

**Understand spending**

- Explore income, net spending, and remaining income, with breakdowns by
  category, card, and merchant.
- Compare billing-month totals with daily purchase activity and review
  financial observations such as unusual expenses and recurring-payment changes.
- See confirmed and estimated recurring payments over the next three months
  and when installment commitments end.

**Manage financial history**

- Search transaction history, maintain merchant categories, and correct
  individual transactions.
- Group transactions into trips or projects while preserving their categories.
- Record full or partial reimbursements while retaining the original charge
  for reconciliation.

## Architecture and privacy

<p align="center"><img src="docs/assets/readme/architecture-navy.png" alt="Local Vue application to local Python HTTP API to private Supabase PostgreSQL database" width="960" /></p>

The Vue 3 and TypeScript frontend and Python HTTP server run on the same
computer. The server accesses the private Supabase PostgreSQL database through
a restricted application role.

Financial records, statements, credentials, and encrypted backups stay out
of Git. The runtime configuration is local.

[Architecture and module boundaries](docs/ARCHITECTURE.md) · [Git privacy workflow](GIT_WORKFLOW.md)

## Supported inputs

| Source | Format |
| --- | --- |
| Isracard | XLSX |
| MAX | XLSX, including immediate and foreign-transaction sheets |
| Bank Leumi | PDF card statements |
| Monthly income | Workbook with `Date`, `Name`, and `Amount` columns |

Apple Numbers files require local conversion before import.

## Getting started

The supported setup uses macOS, Python 3.10+, and a configured private
Supabase database. Follow the [setup guide](docs/OPERATIONS_AND_RECOVERY.md#runtime-configuration-and-secrets)
for the local configuration, CA certificate, and credentials. Then run from
the repository root.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
PYTHONPATH=src:. .venv/bin/python -m clearspend.server \
  --postgresql-config data/postgresql-runtime.json \
  --port 8765
```

Open [the dashboard](http://localhost:8765). Check [API health](http://localhost:8765/api/health)
for `status: ok` and `database: true`.

## Development and documentation

Build the Vue frontend from the repository root.

```bash
cd frontend
npm ci
npm run build
```

Vite writes the production assets to `dist/`. GitHub Actions runs backend,
frontend, browser, and isolated PostgreSQL tests with synthetic data.

- [Documentation index](docs/README.md) · [Testing](docs/TESTING.md)
- [Import and mapping](docs/IMPORT_AND_MAPPING.md) · [Reporting rules](docs/REPORTING_RULES.md)
- [Operations and recovery](docs/OPERATIONS_AND_RECOVERY.md)
