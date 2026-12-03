# Persistent state

SQLite uses WAL and foreign keys. Each successful command writes one runtime event inside the same transaction as its domain changes. The audit process appends a deterministic digest to its ordered event chain without storing request bodies.

The storage process creates a consistent SQLite backup and checks its integrity before atomically replacing `latest.snapshot`. Copy it outside the active volume before removing the volume. Restore to a separate database while the service is stopped, open the copy and run `PRAGMA integrity_check` before switching the configured path.

Schema initialization applies the root domain schema once. Ordered migration files are named by their intended application order and are applied under a write lock. A statement prefixed with `-- @guard <marker> <existence-sql>` is idempotent: it runs only when the existence query returns no row, and its marker is recorded so one-way changes such as `ALTER TABLE ... ADD COLUMN` are never replayed on a database that already has them.

`lookup_renewals` records each continuation lineage with one row per prior lookup. The new lookup column is left empty while the continuation claims the prior lookup and is filled in once the new session is persisted, so two simultaneous continuations serialize on the write lock and only one new lookup survives.
