# ADR-007: Payments database

- Status: accepted
- Date: 2026-03-14
- Owner: Payments platform
- Supersedes: none

## Context

The payments service needs durable relational storage with reliable
backups and a managed operating model.

## Decision

The payments service uses PostgreSQL 16, managed, in region eu-west-1.

## Consequences

Backups run with pg_dump nightly. Failover and patching are handled by
the managed service, so the team does not run database hosts itself.
