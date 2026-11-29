"""Editions: the adapters and app shape for each way Stacks runs.

`desktop` is the local-first Tauri app (the default). `web` is the hosted
edition (docs/plan-dual-edition.md). Core packages import `src.backend.ports`,
never an edition.
"""
