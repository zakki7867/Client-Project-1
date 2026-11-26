# MARINA SHOES ERP — Wholesale & Retail Footwear Management System (Kuwait)

A production-ready web ERP for **MARINA SHOES (Kuwait)** built with **Django 5**, **Django REST Framework**, **HTMX**, **Tailwind CSS**, **WeasyPrint**, and **PostgreSQL** (with SQLite supported for local development).

---

## Architecture & Capabilities
- **7-Group Role-Focused Navigation**: Collapsible sidebar (`Dashboard`, `Sales`, `Inventory`, `Purchases`, `Finance`, `Reports`, `Administration`), Fast HTMX POS (`/sales/pos/`), and bilingual **English / Arabic (`العربية`)** RTL UI.
- **Multi-Location Inventory & Atomic Balances**: `Product -> ProductVariant` (size, color, unique SKU & barcode, 3-decimal `KWD` / `KD` pricing) + `StoreLocation` + `StockBalance` updated atomically via `transaction.atomic()` + `select_for_update()` alongside append-only `StockMovement` rows, transfers, and physical counts.
- **Suppliers & Purchasing**: Kuwait supplier accounts, Purchase Orders, partial/damaged Goods Receipts, Purchase Returns, and Supplier Payments.
- **Customers, Fast POS & Returns**: Wholesale & retail customers, credit limits, chronological Customer Ledger, POS barcode/style search, Sales Orders, Sales Returns, Product Exchanges, and Refunds.
- **Kuwait Invoicing (`KWD` / `KD`, 0.001 Fils Precision)**: 3-decimal `Decimal` arithmetic rounded to `0.001 KWD`, optional tax registration (`StoreSettings.tax_registration_no`), immutable issued invoices (cancellation or credit notes only), Print View, and WeasyPrint PDF export.
- **Email & Password Authentication + 4-Role RBAC**: Email-first login with brute-force lockout (`429`), registration with email verification tokens, password reset with session invalidation, optional per-user module scoping, and strict **4-role RBAC** (`OWNER`, `MANAGER`, `BILLING_STAFF`, `STOREKEEPER`) plus immutable `AuditLog`.
- **Finance & 23 Reports**: Cash Book, Bank/KNET Book, Expenses, Aging Reports, P&L, and 23 paginated CSV/Excel reports.

---

## Local Development Setup

### 1. Virtual Environment & Dependencies
```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements-dev.txt
pre-commit install
```

### 2. Environment Configuration (`.env`)
```bash
cp .env.example .env
```
- **Local Development (SQLite)**: `DEBUG=True` and `DATABASE_URL=sqlite:///db.sqlite3`.
- **Production (PostgreSQL / Docker)**: `DEBUG=False`, a 50+ character `SECRET_KEY`, and `DATABASE_URL=postgres://...`.

### 3. Database Migrations & Development Server
```bash
python manage.py migrate
python manage.py createsuperuser
python manage.py runserver 127.0.0.1:8000
```

### 4. Linting & Test Suite
```bash
ruff check .
pytest
```

---

## Production Deployment & Operations Docs
- **Single Supported Production Path (Docker + Compose + PostgreSQL)**: See [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) and the **First-Run Client Handover Checklist**.
- **Backup & Restore Procedures**: See [docs/BACKUP_RESTORE.md](docs/BACKUP_RESTORE.md).
- **WeasyPrint System Dependencies**:
  - **Linux / Docker**: Included in `Dockerfile` (`libcairo2 libpango-1.0-0 libpangoft2-1.0-0 libgdk-pixbuf-2.0-0 shared-mime-info`).
  - **Windows**: Install GTK3 Runtime (`https://doc.courtbouillon.org/weasyprint/stable/first_steps.html#windows`). Without GTK3 on Windows, invoice PDF falls back to browser Print View (`/invoicing/<id>/print/`).

---

## DEMO ACCOUNTS (Development Only — Never Use in Production)

`python manage.py seed_data` **refuses to run when `DEBUG=False`** and must never be used against production or live client databases. In local development (`DEBUG=True`), `seed_data` creates sample data and these dev-only test accounts:

| Role | Code | Dev Username | Dev Email | Dev Password |
| :--- | :--- | :--- | :--- | :--- |
| Owner | `OWNER` | `owner` | `owner@marinashoes.kw` | `Owner1234!` |
| Manager | `MANAGER` | `manager` | `manager@marinashoes.kw` | `Manager1234!` |
| Billing Staff | `BILLING_STAFF` | `billing` | `billing@marinashoes.kw` | `Billing1234!` |
| Storekeeper | `STOREKEEPER` | `storekeeper` | `storekeeper@marinashoes.kw` | `Store1234!` |
