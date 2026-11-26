# Backup & Restore Guide — MARINA SHOES ERP

Protect production database records (`postgres_data`), uploaded files (`media_data`), and generated backup archives (`backup_data`).

---

## 1. Docker / PostgreSQL Automated Backups

### Manual Backup Using Helper Script (`scripts/backup_postgres.sh`)
From inside the running container or host with `DATABASE_URL` set:
```bash
docker compose exec web python manage.py db_backup --output-dir /app/backups
```

Or directly via PostgreSQL client tools:
```bash
docker compose exec -T db pg_dump -U "${POSTGRES_USER:-marina_user}" -Fc "${POSTGRES_DB:-marina_shoes}" > "./backups/marina_shoes_$(date +%Y%m%d_%H%M%S).dump"
```

### Backing Up Uploaded Media Files (`media_data` Volume)
```bash
docker run --rm -v marina_media_data:/data -v "$(pwd)/backups:/backup" alpine \
  tar czf "/backup/media_$(date +%Y%m%d_%H%M%S).tar.gz" -C /data .
```

### Scheduling Daily Cron Backups (Linux Host)
Add to host crontab (`crontab -e`):
```cron
0 2 * * * cd /opt/marina-shoes && docker compose exec -T web python manage.py db_backup --output-dir /app/backups >> /var/log/marina_backup.log 2>&1
```
Sync `./backups` (or the `backup_data` Docker volume) off-site nightly (encrypted S3/R2 or remote NAS).

---

## 2. Verifying & Restoring a Backup

### Dry-Run Integrity Verification
Always verify a dump file before relying on it or restoring over production:
```bash
docker compose exec web python manage.py db_restore /app/backups/<backup_file> --verify-only
```

### Full Database Restore (Maintenance Window)
1. Stop web traffic (`docker compose stop web`) to prevent writes mid-restore.
2. Take a safety snapshot first!
3. Restore via CLI or `scripts/restore_postgres.sh`:
   ```bash
   DATABASE_URL="postgres://marina_user:<password>@localhost:5432/marina_shoes" \
     ./scripts/restore_postgres.sh ./backups/<file>.dump
   ```
   Or inside Docker:
   ```bash
   docker compose exec -T db pg_restore --clean --if-exists --no-owner \
     -U "${POSTGRES_USER:-marina_user}" -d "${POSTGRES_DB:-marina_shoes}" < ./backups/<file>.dump
   ```
4. Apply any newer migrations (`docker compose --profile release run --rm migrate`).
5. Restart web workers (`docker compose start web`) and verify `GET /healthz/` returns `200 OK`.

---

## 3. Quarterly Restore Drill Checklist
- [ ] Pull the latest nightly backup + media tarball onto an isolated staging container.
- [ ] Run `db_restore --verify-only` and perform a full restore into staging Postgres.
- [ ] Confirm invoice totals, `StockBalance` counts matching `StockMovement` sums, and `/healthz/` HTTP `200`.
