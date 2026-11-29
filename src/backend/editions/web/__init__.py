"""The hosted web edition (docs/plan-dual-edition.md).

Phase 3 adds its database: `postgres.PostgresDatabase` behind the same
`Database` port the desktop's SQLite adapter fills, with the Postgres
baseline under `common/migrations/postgres/`. Identity, metering, the model
proxy and the app itself arrive in phase 4.
"""
