# Payments database migration, 2026-12

- Date: 2026-12-08
- Status: completed
- Change owner: Priya Raman

## Summary

The payments database was migrated from PostgreSQL 16 to MySQL 8.4
after a vendor consolidation.

## Cut-over

Cut-over completed on 2026-12-08. The payments service now reads and
writes MySQL 8.4 in eu-west-1.

## Backups

Backups now use mysqldump on a nightly schedule. The old pg_dump jobs
have been retired.
