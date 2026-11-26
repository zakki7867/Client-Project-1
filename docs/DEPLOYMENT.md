# Deployment Guide (Docker + PostgreSQL)

MARINA SHOES ERP uses **Docker + Docker Compose + PostgreSQL** as its single supported production deployment path.

---

## 1. Prerequisites
- Docker Engine & Docker Compose plugin (`docker compose version`)
- Reverse proxy terminating TLS (Nginx, Caddy, or Traefik) forwarding `X-Forwarded-Proto: https` and `Host`
- Managed or containerized PostgreSQL 16 (configured in `docker-compose.yml`)
- Optional SMTP relay credentials for email verification and password reset emails

---

## 2. Production Environment Variables (`.env`)
Copy `.env.example` to `.env` on the server and configure production values:

```env
DEBUG=False
SECRET_KEY=<generate-50+-char-random-secret-key>
SITE_URL=https://erp.marinashoes.kw
ALLOWED_HOSTS=erp.marinashoes.kw
CSRF_TRUSTED_ORIGINS=https://erp.marinashoes.kw

POSTGRES_DB=marina_shoes
POSTGRES_USER=marina_user
POSTGRES_PASSWORD=<strong-db-password>
DATABASE_URL=postgres://marina_user:<strong-db-password>@db:5432/marina_shoes
DB_CONN_MAX_AGE=60

DEFAULT_CURRENCY_CODE=KWD
DEFAULT_CURRENCY_SYMBOL=KD
TIME_ZONE=Asia/Kuwait
SECURE_SSL_REDIRECT=True

EMAIL_HOST=smtp.yourprovider.com
EMAIL_PORT=587
EMAIL_HOST_USER=your-smtp-user
EMAIL_HOST_PASSWORD=your-smtp-password
EMAIL_USE_TLS=True
DEFAULT_FROM_EMAIL=MARINA SHOES <noreply@marinashoes.kw>

# Optional Sentry Error Monitoring
SENTRY_DSN=
SENTRY_TRACES_SAMPLE_RATE=0.0
SENTRY_ENVIRONMENT=production
```

Notes:
- `config/settings/production.py` raises `ImproperlyConfigured` if `DEBUG=True`, `SECRET_KEY` contains `"change-me"`, or `len(SECRET_KEY) < 50`.
- Static files are compiled and hashed into `staticfiles/` at Docker build time via `collectstatic --noinput --clear`.
- `/healthz/` bypasses SSL redirect and `ALLOWED_HOSTS` checks so container health probes (`curl -fsS http://127.0.0.1:8000/healthz/`) work cleanly behind TLS proxies.

---

## 3. Build, Release Migration, and Start

Migrations run as an explicit release step **never automatically on every web worker boot**:

```bash
# 1. Build application image (installs deps without compilers & compiles staticfiles)
docker compose build

# 2. Start PostgreSQL and wait until healthy
docker compose up -d db

# 3. Run schema migrations as a separate release command
docker compose --profile release run --rm migrate

# 4. Create the Owner account (only on initial setup)
docker compose run --rm web python manage.py createsuperuser

# 5. Start the web server (Gunicorn with 4 workers, mounted media & backup volumes)
docker compose up -d web
```

Verify health:
```bash
curl -fsS http://127.0.0.1:8000/healthz/
# Expected: {"status": "ok", "database": "ok"}
```

---

## 4. Upgrading a Running Deployment
```bash
git pull origin main
docker compose build
docker compose --profile release run --rm migrate
docker compose up -d web
```

---

## 5. First-Run Client Handover Checklist

Complete every item before handing the live system to client staff:

- [ ] **Strong Secrets**: `SECRET_KEY` is >= 50 random characters, `DEBUG=False`, and `POSTGRES_PASSWORD` is unique.
- [ ] **HTTPS & Domain**: Reverse proxy serves valid TLS certificate; `SITE_URL`, `ALLOWED_HOSTS`, and `CSRF_TRUSTED_ORIGINS` match the client domain.
- [ ] **No Demo Accounts**: Confirm `seed_data` was **not** run in production (`seed_data` blocks when `DEBUG=False`) and delete/disable any temporary test users.
- [ ] **Owner Account Created**: Owner (`OWNER` role) signs in via email + password at `/accounts/login/` and verifies `email_verified=True`.
- [ ] **Store Settings Configured (`/core/settings/`)**: Set Store Name, Phone, Address, optional `tax_registration_no`, Currency (`KWD` / `KD`), `allow_negative_stock`, invoice prefix/format, and terms.
- [ ] **Stores & Warehouses (`/core/locations/`)**: Verify default showroom and any warehouses exist and one active default is marked.
- [ ] **Staff Accounts Created (`/accounts/users/`)**: Create `MANAGER`, `BILLING_STAFF`, and `STOREKEEPER` accounts with verified emails and assigned store locations.
- [ ] **Email & PDF Smoke Test**: Trigger a password reset or verification email to confirm SMTP delivery; open `/invoicing/<id>/pdf/` to verify WeasyPrint PDF rendering.
- [ ] **Backup & Restore Verified**: Take an initial backup (`docs/BACKUP_RESTORE.md`) and verify restore check passes cleanly.
