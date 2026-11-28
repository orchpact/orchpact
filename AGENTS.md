# Contributor instructions

- Keep this repository independently installable with `uv sync --frozen`. Source lives in `src/orchpact`.
- Keep application rules in workflow definitions. The first application is the report assistant.
- Preserve server-side authorization, workspace isolation, immutable execution snapshots, and binding of user actions to specific candidates. For paid effects, preserve the original payer, idempotency, and receipt recovery. An unknown paid outcome requires reconciliation before retry.
- Ordinary tests must run offline without paid providers or generated-code execution. Database tests use an isolated PostgreSQL instance. Back up a deployed instance's database and paired file directory together.
- Keep secrets, user content, uploads and runtime state out of Git. Use Conventional Commits.
