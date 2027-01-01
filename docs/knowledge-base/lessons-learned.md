# Lessons Learned

Append-only log. Each entry: date, summary, root cause, fix applied, prevention.

<!-- last updated: 2026-11-01 -->

---

## 2026-11-01 — Postgres CI failures: int-to-boolean mismatch, SQLite WHERE 1, sqlite_master/PRAGMA, and missing created_at on chunks inserts

*Summary:* After the tester converted bypass tests to use `get_connection`, four distinct classes of Postgres incompatibility surfaced in CI that were invisible on SQLite.

**Bug 1 — Python int 0/1 bound to BOOLEAN column (`tests/master/test_event_actions.py`).** `test_disabled_action_not_dispatched` called `_insert_event_action(enabled=0)`. Even though `_insert_event_action`'s signature declares `enabled: bool`, Python does not enforce type annotations at runtime, so the integer 0 passed straight through to the qmark shim and was bound as `smallint`. Postgres rejects `smallint` at a `BOOLEAN` column without an implicit cast. SQLite accepts 0/1 natively. The `_BOOLEAN_COLS` rewriter described in the 2026-10-25 entry was removed in M1; the current contract is that callers must pass `True`/`False`, enforced by the sqlite3 lint guard — which only catches literal `0`/`1` in SQL text, not bound integer *variables*.

*Root cause:* Caller passed an integer literal `0` at a boolean keyword argument. The lint guard catches literals in SQL strings, not Python values in function calls.

*Fix applied:* Changed `enabled=0` to `enabled=False` at the call site (test-only fix).

**Bug 2 — `WHERE 1` is invalid in Postgres (`tests/master/test_event_actions.py`).** `test_llm_session_id_shared_across_topics_workspace_scope` used `UPDATE staffs SET adapter='codex' WHERE 1`. Postgres requires a boolean expression in WHERE; the integer 1 is not implicitly boolean. SQLite treats any non-zero integer as true.

*Root cause:* SQLite-style `WHERE 1` used as a "match all rows" shorthand that Postgres rejects.

*Fix applied:* Changed to `WHERE TRUE` (test-only fix).

**Bug 3 — `sqlite_master` / `PRAGMA table_info` in schema tests (`tests/master/test_orchestration.py`).** `test_tasks_table_exists` queried `SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'` and `test_messages_envelope_columns_exist` used `PRAGMA table_info(messages)`. Both are SQLite-only introspection mechanisms.

*Root cause:* Tests written against SQLite's system catalog rather than the portable `sqlalchemy.inspect()` API. Unlike the `sqlite_only`-marked backfill tests, these tests have no dialect-specific *reason* to use SQLite introspection — they are checking schema existence which is a generic concern.

*Fix applied:* Replaced both tests with calls to `schema_info(db_url)` from `src/master/db/__init__.py`, which uses `sqlalchemy.inspect()` and works on all backends. The tests now also verify Postgres schema correctness, not just SQLite (test-only fix).

**Bug 4 — `INSERT INTO chunks` omits `created_at` (tests/test_master_replay.py).** The baseline migration (`alembic/versions/000000000001_baseline.py`) dropped the SQLite-only `server_default` for `chunks.created_at` (previously `unixepoch('now','subsec')`). The column is `NOT NULL`. The design requires every INSERT site to supply `created_at` explicitly via `time.time()`. The test helper `_insert_chunks` and one inline INSERT loop in `test_replay_events_are_in_seq_order` both omitted it. SQLite silently stored NULL (column had no server_default but SQLite's NULL affinity coercion meant the NOT NULL constraint was not enforced on the insert); Postgres raised `NotNullViolation`.

*Root cause:* Test helpers not updated after the `server_default` was removed from the baseline; SQLite's looser constraint enforcement hid the gap.

*Fix applied:* Added `created_at=time.time()` to both INSERT sites in `tests/test_master_replay.py`. Also added `import time` to the module. The single production INSERT INTO chunks in `src/master/mqtt_client.py` already supplies `created_at`; no production fix was needed.

*Prevention:* (1) When a column's `server_default` is removed in a migration, grep every INSERT site (both src/ and tests/) for that table and confirm each one supplies the value. The lint guard for bare `sqlite3.connect` catches *connection* bypasses but not *value* bypasses. (2) Boolean column callers must pass `True`/`False`, never integer `0`/`1`. The existing lint guard (`test_no_bare_bool_literals_in_boolean_columns`) catches literal integers in SQL text — extend it or document that it does not catch Python-level int variables. (3) `WHERE 1` is a SQLite-ism; always use `WHERE TRUE` when no filter condition is needed on Postgres-targeted code.

---

## 2026-10-31 — SQLite permissive GROUP BY hides Postgres failures; swallowed exceptions and hard-coded SQLite paths in tests compound the blind spot

*Summary:* After migrating staging to Postgres, two SQL queries that worked fine on SQLite failed silently or visibly on Postgres. The "Recent Topics" sidebar was empty because `GET /api/topics/recent` returned 500. Stale-stream cleanup (`_close_stale_streams`) was permanently dead but logged no visible error because its exception handler swallowed the failure. Neither bug surfaced in CI because the tests for these paths either did not exist or were wired to hard-coded SQLite files, so the Postgres CI leg never exercised the broken queries.

**Bug 1 — `list_recent_topics` GROUP BY (`src/master/topics.py`).** The query selected `w.name AS workspace_name` from a joined `workspaces` table while grouping only by `t.id`. SQLite accepts bare non-aggregated columns in a GROUP BY query; Postgres raises `column "w.name" must appear in the GROUP BY clause or be used in an aggregate function`. No test existed for `GET /api/topics/recent`, so the Postgres CI leg never caught it.

*Root cause:* SQLite extends its GROUP BY permissiveness to all selected columns, not just those functionally dependent on the grouped key. Postgres enforces the SQL standard: only columns that are functionally dependent on the grouped key (via a primary-key relationship within the same table) may appear bare; columns from joined tables always require explicit inclusion in GROUP BY.

*Fix applied:* Extended `GROUP BY t.id` to `GROUP BY t.id, t.workspace_id, t.subject, t.created_at, w.name`. All five columns are constant per grouped `t.id` row so the semantics are identical on both databases.

**Bug 2 — `_close_stale_streams` GROUP BY (`src/master/main.py`).** The query grouped by `c.message_id` while selecting `c.topic_id` and `c.agent_name`. Because `message_id` is not the primary key of `chunks`, Postgres raised the same error class. The outer `except Exception: LOGGER.exception("master.stale_stream_query_failed"); return` block swallowed the error, so stale streams were never closed but no alarm fired. The existing tests for this function all passed a hard-coded SQLite file path directly to `_close_stale_streams`, bypassing `DATABASE_URL` entirely; the Postgres CI leg ran them on SQLite.

*Root cause:* Same SQLite permissive GROUP BY. Additionally, `message_id` is not the primary key of `chunks`, so Postgres cannot infer functional dependency even within the same table.

*Fix applied:* Extended `GROUP BY c.message_id` to `GROUP BY c.message_id, c.topic_id, c.agent_name`.

**Coverage hole.** The `stale_db` fixture in `tests/master/test_main.py` creates a fresh SQLite DB at `tmp_path / "stale_test.db"` and calls `init_db(path)`, then passes that path directly to the function under test via `_close_stale_streams(stale_db, settings)`. Because `get_connection(explicit_sqlite_path)` resolves the path to a SQLite URL regardless of `DATABASE_URL`, all stale-stream tests ran on SQLite even on the Postgres CI leg. The new regression test `test_stale_stream_query_succeeds_on_configured_backend` uses `app.state.db_path` (set by the lifespan from `DATABASE_URL`) so it exercises the real configured backend.

*Tests with hard-coded SQLite paths identified:* `tests/master/test_main.py` (the entire `stale_db` fixture group — 10 tests, acceptable because they test business logic that is dialect-independent once the GROUP BY is fixed); `tests/test_master_chunks.py` (4 occurrences); `tests/test_master_replay.py` (5 occurrences); `tests/master/test_event_actions.py` (~40 occurrences); `tests/master/test_orchestration.py` (~10 occurrences); plus smaller counts in `test_notify.py`, `test_mqtt_client.py`, `test_topic_export.py`, and the `tests/master/db/` suite. Most of these tests exercise business logic, not raw SQL, and their helper functions use `sqlite3.connect` only for seeding/reading — the application code paths they call go through `get_connection` and therefore exercise whatever `DATABASE_URL` resolves to.

**Timestamp format.** No format mismatch found. All `created_at` columns in `topics` and `messages` are `sa.Text()` and are always written as `%Y-%m-%dT%H:%M:%SZ` by every code path in `_now()`. The `COALESCE(MAX(m.created_at), t.created_at)` in `list_recent_topics` mixes two TEXT columns in the same ISO 8601 / `Z`-suffix format, so lexicographic `ORDER BY` is correct. `chunks.created_at` is `sa.Float()` (Unix epoch); the comparison in `_close_stale_streams` is numeric, not textual — no issue.

**Runbook fix.** `docs/guides/runbooks/master-agent.md` had two errors in the SQLite inspection snippet: the path `/data/master/master_data.db` is wrong (the `master_data` volume mounts to `/data` in the inspection container, so the file is at `/data/master_data.db`), and `python:3.11-slim` has no `sqlite3` CLI. Fixed to use `python -c "import sqlite3; ..."` with the correct path and the `mode=ro` URI flag.

*Prevention:* (1) Every API endpoint must have at least one test that executes against the configured backend — use `TestClient(app)` with `_set_test_database_url` in effect, not a fixture that creates its own SQLite file. (2) Any fixture that seeds test data must use `get_connection(db_path)` (or the app's state), not `sqlite3.connect`, so it runs on the same backend as the code under test. (3) When a function wraps a DB query in a broad `except Exception: logger.exception(...)`, the exception label must appear in at least one test's `caplog` assertion so that a silent failure cannot slip through a CI run. (4) When adding a SQL query with `GROUP BY`, always check whether every selected non-aggregate column is either the grouped key, functionally dependent on it within the same table, or explicitly included in the `GROUP BY` list — SQLite's permissive mode will not catch violations.

---

## 2026-10-29 — SQLite URL to missing file silently creates empty DB; Compose project name controls which volume gets mounted

*Summary:* Two distinct but related hazards surfaced during code review of the snapshot/migrate tooling (PR #272, issue #268 M1).

**Hazard 1 — pysqlite silently creates an empty database.** Passing a `sqlite+pysqlite:///file:...` URL to SQLAlchemy when the file does not exist causes pysqlite to create a new zero-byte database at that path rather than raising an error. The snapshot exporter would open the (now newly created) empty DB, find no rows in any table (since all are skipped with "warning: table not found"), write a valid-looking manifest with zero row counts, and report `Provider migration complete.` — silently losing all data.

*Root cause:* SQLite's default open mode is read-write-create. Without an explicit `mode=ro` URI flag or a pre-existence check, any access to a non-existent path creates a new file.

*Fix applied:* `export_snapshot` now extracts the filesystem path from any `sqlite+pysqlite://` URL via `sqlalchemy.engine.make_url`, checks `Path.exists()` before opening, and exits non-zero with a clear message when the file is absent. SQLite sources are opened via a read-only URI (`mode=ro&uri=true`) so the engine can never write to the source under any code path. Missing tables also cause an immediate error instead of a warn-and-skip.

**Hazard 2 — Docker Compose project name controls which named volume is mounted.** `docker compose run` creates a one-off container from the service definition, inheriting all declared volumes. The `master_data` volume is mounted at `/opt/codex-slack/data/master` inside the container, so `master_data.db` is accessible there without an extra `-v` flag — but only when the command uses `-p <project>` matching the running stack. Without the correct project name, Compose silently mounts a new empty volume instead of the live data volume, and the migration tool would see a missing or empty SQLite file.

*Root cause:* Docker Compose generates volume names as `<project>_<volume-name>`. If the project name differs between the running stack and the one-off `run` command, a different (possibly brand-new) volume is used.

*Fix applied:* The runbook now documents the `-p <project>` flag on every `docker compose` command, explains how to find the project name (`docker compose ls`, `docker volume ls | grep master_data`), and adds a pre-flight `ls` step to confirm the SQLite file is visible inside the container before starting the migration.

*Prevention:* (1) Always open SQLite sources with the URI `mode=ro` flag in any tool that must never modify the source. (2) In runbooks that use `docker compose run` against a named volume, always specify `-p <project>` and include a pre-flight step that verifies the expected files are visible inside the container before running the actual operation.

<!-- last updated: 2026-10-24 -->

---

## 2026-10-24 — litellm loads .env into os.environ at import time unless LITELLM_MODE=PRODUCTION is set first

*Summary:* Importing any `mr_deed.models` class triggers a litellm import, which calls `dotenv.load_dotenv()` at module load time unless `LITELLM_MODE` is already set to `PRODUCTION` in the environment. In the agent container, this silently overwrites values in `os.environ` with whatever is in a `.env` file if one happens to exist — including per-turn secrets that were intentionally kept out of the process environment (they live in `LocalEnvironment.env` dicts instead). For a long-lived in-process runner this is not an immediate exploit, but it breaks the env-hygiene contract established for mr-deed turns (ADR-0018 §9) and could poison future turns.

*Root cause:* litellm's `utils.py` calls `load_dotenv()` unconditionally at import time unless `LITELLM_MODE == "PRODUCTION"`. This is a litellm-level design choice; the flag gates other litellm features too, but `PRODUCTION` is the right value for server contexts.

*Fix applied:* `mr_deed_runner._import_mr_deed()` calls `os.environ.setdefault("LITELLM_MODE", "PRODUCTION")` before any `import mr_deed.*` statement. `setdefault` avoids overriding an operator-set value. The unit test MD-U-02 excludes this one key when asserting `os.environ` is unchanged by the import.

*Prevention:* Any library that calls dotenv at import time will silently load `.env` files in every process that imports it. When embedding such a library in a long-lived in-process runner, gate its import behind an env-flag check and document the flag in the config reference. Never rely on "the container has no `.env` file" as a safety net — the flag is the only reliable guard.

---

## 2026-10-04 — Switched claude-code off npm entirely, onto Anthropic's native installer

*Summary:* After three successive npm-specific fixes for `claude-code` (GHA cache-bust, Node 22 bump for `engines`, `--allow-scripts` for the postinstall block — all three previous entries), switched the CLI's install mechanism off npm entirely rather than keep patching around npm's behavior changes.

*Root cause (of the pattern, not a single bug):* Every prior fix in this chain was npm silently changing default behavior out from under an unpinned `npm install -g @anthropic-ai/claude-code` — stale GHA layer cache, then `engines`-based version capping, then default-on `allowScripts` script blocking. Each fix solved one symptom and surfaced the next. `claude-code` ships an official native installer (`https://claude.ai/install.sh`) that downloads a checksum-verified platform-specific binary directly — no Node, no npm, no `engines` field, no lifecycle scripts to block.

*Fix applied:* Removed `@anthropic-ai/claude-code` from every `npm install -g` invocation (`Dockerfile`, `Dockerfile.agent-minimal`, `Dockerfile.test` — `@openai/codex` stays on npm, it has no equivalent native installer and no install scripts of its own). Added `curl -fsSL https://claude.ai/install.sh | bash` as its own `RUN` step, placed *after* `USER appuser` is set so it installs into `/home/appuser/.local/bin` (the installer's fixed location — it has no override flag). Added `ENV PATH="/home/appuser/.local/bin:${PATH}"` right after, since the installer only offers to append to `~/.bashrc`, which isn't sourced in non-interactive `docker exec`/entrypoint contexts — confirmed this by actually running the installer locally with an isolated `$HOME` before touching Docker at all. Kept the existing `CODEX_CLI_CACHE_BUST` arg wired into this new RUN too, since "always fetch latest" is still subject to the same Docker/GHA layer-cache staleness as before. The build-time `~/.local/bin/claude --version` call fails the build immediately if the binary doesn't materialize, instead of silently shipping a broken image.

*Not reverted:* The Node 22 bump and npm self-upgrade from the previous two entries are no longer strictly required now that `claude-code` isn't installed via npm at all — `codex`'s own `engines` (`>=16`) never needed Node 22, and the frontend's Arborist bug was specific to Node 22's bundled npm. Left both in place rather than reverting, since they're already validated working end-to-end (`v4.20-rc16`) and reverting them would mean re-validating a second untested combination for no concrete benefit — flagged as an optional future simplification, not done speculatively.

*Prevention:* When a tool ships both an npm package and an official native installer, and the npm path keeps breaking on upstream npm behavior changes rather than anything in this repo's control, prefer the native installer — it removes an entire category of recurring breakage rather than chasing it fix-by-fix. Before wiring a new "always latest" install step into a Dockerfile, actually run it locally (isolated `$HOME`/prefix, no Docker needed) to see exactly where it places files and what PATH/profile assumptions it makes, rather than discovering that from a failed CI build or a user's runtime error.

---

## 2026-10-04 — npm self-upgrade (previous entry) silently blocked claude-code's native-binary postinstall

*Summary:* `v4.20-rc15` built and pushed clean, but a live agent container rebuilt from it reported `claude native binary not installed` at runtime, even though `which claude` found the shim and the CI build log showed `claude-code@2.1.289` "installed" successfully.

*Root cause:* The `npm install -g npm@latest` added in the previous entry self-upgrades npm to `12.2.0`. Starting at some npm version in that range (confirmed present in `12.2.0`, absent in the NodeSource-bundled `10.9.9`), npm added a default-on `allowScripts` security feature that silently **skips** lifecycle scripts (postinstall, etc.) for any package not explicitly allowlisted — printing only a `npm warn install-scripts ... blocked because they are not covered by allowScripts` notice, not an error. `@anthropic-ai/claude-code`'s postinstall (`install.cjs`) is what downloads/links its platform-specific native binary; with the script blocked, the package "installs" (the JS shim lands in place) but the binary never does. `@openai/codex` has no install scripts, so it was never affected. `Dockerfile.agent-minimal` never self-upgrades npm (stays on the NodeSource-bundled version), so it was never exposed to this either — only `Dockerfile` (master image, via `Dockerfile.base`) and `Dockerfile.test` hit it, both of which build on top of the self-upgraded base image.

*Fix applied:* Added `--allow-scripts=@anthropic-ai/claude-code` to the `npm install -g` invocations in `Dockerfile` and `Dockerfile.test`. Reproduced locally first (downloaded Node 22.23.3 standalone, matched the exact CI sequence: self-upgrade npm, then install claude-code) to confirm both the failure and the fix before touching CI again — avoided burning another RC tag on a guess.

*Prevention:* Any time a Dockerfile explicitly upgrades a package manager to "latest" (npm, pip, etc.), re-verify that every package installed afterward with scripts/postinstall steps still actually runs them — newer major versions of the package manager itself can silently change script-execution defaults. Before trusting a CI "install succeeded" log line, check for `npm warn` lines near it; a non-fatal warning can still mean the thing you actually needed (a native binary, a generated file) never materialized. When debugging Docker-build-only npm behavior, reproducing locally with a matching standalone Node/npm version (no Docker needed) is much faster than iterating through CI/RC tags.

---

## 2026-10-04 — Node 22 bump (previous entry) broke frontend `npm ci`: nodesource's bundled npm 10.9.9 has an Arborist null-deref bug

*Summary:* Tagging `v4.20-rc13` to validate the Node 22 bump (previous entry) triggered a real CI rebuild of both `codex-slack-base` and `codex-slack-master`. `agent-minimal` built fine and confirmed `claude-code@2.1.289` installed correctly. `master` failed: `cd frontend && npm ci --prefer-offline 2>/dev/null || npm install` died with `npm error Cannot read properties of null (reading 'edgesOut')`.

*Root cause:* No `frontend/package-lock.json` is committed to the repo, so this step always builds npm's dependency tree (Arborist) from scratch off `package.json` alone. The npm version NodeSource's `setup_22.x` happens to bundle (`10.9.9`) has a reproducible Arborist null-dereference when resolving this frontend's dependency graph with no lockfile to start from — both `npm ci` and its `npm install` fallback hit the same crash, since the bug is in tree-building, not lockfile validation. `agent-minimal` never hit this because it has no frontend build step at all.

*Fix applied:* Added `npm install -g npm@latest` immediately after the NodeSource `nodejs` install in `Dockerfile.base` (the image `Dockerfile`'s `prod`/`test` stages and `Dockerfile.test` build from), so every subsequent npm invocation in the image uses a current npm rather than whatever patch version NodeSource happened to bundle for that Node major. `Dockerfile.agent-minimal` was left unchanged since it has no exposure to this bug and the fix should stay scoped to where it's needed.

*Prevention:* Don't trust the npm version bundled by a NodeSource/Node installer to be bug-free for a from-scratch dependency resolution — pin/upgrade npm explicitly right after installing Node, especially in images that run `npm ci`/`npm install` against a repo with no committed lockfile. When bumping a Node major for an `engines` requirement (see previous entry), always re-run a real build of every Dockerfile that does `npm install`/`npm ci` on application dependencies, not just the one that was mechanically required to change — a working CLI install doesn't prove the frontend build still works.

---

## 2026-10-04 — cache-bust fixed the layer, but claude CLI still frozen: npm silently honors `engines` over `latest`

*Summary:* After shipping the GHA-cache-bust fix below (same day, previous entry), an agent container rebuilt from the resulting `v4.20-rc12` image still reported `claude --version` as `2.1.197` while the npm registry's actual `latest` dist-tag was `2.1.289`. Build logs confirmed the cache-bust *did* work — `npm install -g` genuinely re-ran (no `CACHED` step) — so the staleness had a second, independent cause.

*Root cause:* `npm install -g <pkg>` with no version specifier does not simply install the registry's `latest` dist-tag — if the current Node runtime fails the package's `engines.node` range, npm silently resolves to the highest version whose `engines` the running Node satisfies instead (only a non-fatal `EBADENGINE` warning, no error). `@anthropic-ai/claude-code` bumped `engines.node` to `>=22.0.0` starting at version `2.1.198`; every version before that (through `2.1.197`) only required `>=18.0.0`. Both `Dockerfile.base` and `Dockerfile.agent-minimal` install Node via `deb.nodesource.com/setup_20.x`, so npm was mechanically incapable of ever installing `2.1.198` or later — no matter how aggressively the Docker layer cache was busted, the registry resolution itself was capped at `2.1.197`, the last Node-20-compatible release. `@openai/codex`'s `engines.node` (`>=16`) never exceeded Node 20, which is why only `claude`, not `codex`, appeared stale.

*Fix applied:* Bumped the NodeSource setup script from `setup_20.x` to `setup_22.x` in both `Dockerfile.base` and `Dockerfile.agent-minimal`, with a comment explaining why the Node major must track the CLI packages' `engines` requirement. Kept the `CODEX_CLI_CACHE_BUST` fix from the previous entry — it's still required; it just wasn't sufficient on its own.

*Prevention:* When a `RUN npm install -g <pkg>` step is meant to always track "latest," two independent things can freeze it: the Docker/CI layer cache (previous entry) and the installed Node major silently capping npm's resolution via `engines`. Verifying only "did the RUN layer actually execute" is not enough — confirm the *installed version* against the registry's real `dist-tags.latest`, and check whether a recent upstream release raised its `engines.node` floor past what the image ships.

---

## 2026-10-04 — codex/claude CLI version frozen at whatever first built the npm-install layer

*Summary:* The built `codex-slack-master` and `codex-slack-agent-minimal` images always shipped the same `codex`/`claude` CLI versions, even after pushing a new master commit, retagging, or forcing a rebuild.

*Root cause:* `Dockerfile` / `Dockerfile.agent-minimal` install the CLIs with a plain `RUN npm install -g ${CODEX_NPM_PACKAGE} ${CLAUDE_NPM_PACKAGE}`. `build-push.yml` uses `cache-from: type=gha` / `cache-to: type=gha,mode=max` for both build jobs. Docker/Buildx cache keys a `RUN` layer on its instruction text plus the preceding layers' cache keys — none of which change between builds (base image tag, ARGs, and the RUN command text are all static) — so Buildx always served the cached layer from the *first* build that ever populated the GHA cache for that scope, and `npm install` never actually ran again. `Dockerfile.base`'s own comment ("they update daily … installed in each consumer Dockerfile so every build picks up the latest version") documents the intent this cache behavior was silently defeating.

*Fix applied:* Added an `ARG CODEX_CLI_CACHE_BUST=0` immediately before the install `RUN` in both Dockerfiles, referenced inside the `RUN` so changing it invalidates the cache from that instruction onward (prior layers, e.g. apt installs, stay cached). `build-push.yml` passes `CODEX_CLI_CACHE_BUST=${{ github.run_id }}-${{ github.run_attempt }}` as a build-arg for both the `master` and `agent-minimal` jobs, guaranteeing a fresh value — and therefore a fresh `npm install -g` — on every CI run. Also added `npm list -g --depth=0` after the install so the resolved CLI versions are visible in build logs for future debugging.

*Prevention:* Any `RUN` step whose job is "always fetch the latest X" (not pinned to a version) is incompatible with `cache-from: type=gha` unless it has an explicit cache-busting input. When adding GHA layer caching to a Dockerfile, audit for `RUN` steps that intentionally float (no version pin, no lockfile) and give each one a cache-bust ARG wired to a per-run-unique value in the workflow.

---

## 2026-10-25 — Postgres rejects Python int (0/1) for BOOLEAN columns; `_fix_insert_bool_literals` and bool coercion are the remedies

*Summary:* After the M1 database provider switch, INSERT statements that bound Python integer `0` or `1` to BOOLEAN columns (e.g. `messages.silent`, `staffs.is_default`, `event_actions.enabled`) silently failed on Postgres with `psycopg.errors.ProgrammingError: column "silent" is of type boolean but expression is of type integer` — even though the same statements worked fine on SQLite (which stores booleans as 0/1 natively).

*Root cause:* psycopg3 sends Python `int` as Postgres `int4`. Postgres has no implicit `int4 → boolean` cast. SQLite accepts 0/1 for any affinity. Two separate code paths triggered this:
1. **Literal 0/1 in SQL text** (e.g. `INSERT INTO messages (..., silent, ...) VALUES (..., 0, ...)`): these don't go through parameter binding at all.
2. **Integer parameters at BOOLEAN column positions** in qmark-style legacy SQL: the conversion to named params preserves the Python `int` type, which psycopg3 sends as `int4`.

*Fix applied:* Two helpers in `src/master/db/__init__.py`:
- `_fix_insert_bool_literals(sql)`: parses INSERT column lists, identifies BOOLEAN column positions from `_BOOLEAN_COLS`, and rewrites literal `0`/`1` in the VALUES clause to `false`/`true` before passing SQL to SQLAlchemy. Only called for non-SQLite dialects.
- `_qmark_to_named(..., coerce_bool_positions=...)`: during qmark→named conversion, casts `int` values at BOOLEAN column positions to `bool` so psycopg3 sends them as `boolean` not `int4`.

The `_BOOLEAN_COLS` dict enumerates every BOOLEAN column per table; it must be kept in sync when new BOOLEAN columns are added.

*Prevention:* When adding a BOOLEAN column to any table, also add it to `_BOOLEAN_COLS` in `db/__init__.py` and `BOOLEAN_COLUMNS` in `db/snapshot.py`. Write a test that inserts `False`/`True` via the shim and reads the row back on Postgres — SQLite will not catch this class of bug.

---

## 2026-10-25 — `DATABASE_URL` is intentionally empty in docker-compose.postgres.yml; the safety net depends on it

*Summary:* During review of the Postgres compose overlay, it was tempting to default `DATABASE_URL` to the bundled Postgres URL inside the compose file itself (e.g. `DATABASE_URL: ${DATABASE_URL:-postgresql+psycopg://master:${POSTGRES_PASSWORD}@postgres:5432/master}`). Doing so would break the SQLite-upgrade safety net in `sqlite_safety_check()`.

*Root cause:* `sqlite_safety_check()` checks `os.getenv("DATABASE_URL", "").strip()`. If the compose file injects a non-empty `DATABASE_URL`, the check sees it as "operator has expressed intent" and skips the safety check — meaning an operator who upgrades from SQLite to v5.0 without reading the release notes could silently start against an empty Postgres and lose their SQLite data from view (it's still on disk, but master doesn't see it). The design explicitly requires the compose file to pass `DATABASE_URL: ${DATABASE_URL:-}` (empty fallback) so master is responsible for building the bundled URL and also for running the safety check when the variable is not set.

*Fix applied:* `docker-compose.postgres.yml` uses `DATABASE_URL: ${DATABASE_URL:-}`. Master builds the bundled URL from `POSTGRES_PASSWORD` in `resolve_db_url()` when `DATABASE_URL` is unset. The comment in the compose file explains this explicitly.

*Prevention:* Never default `DATABASE_URL` to a Postgres URL in compose. The safety net, the URL-building logic, and the test fixture behavior all depend on "unset DATABASE_URL means Postgres default, but only after the safety check". Any attempt to "help" by filling in the URL in compose defeats the check.

---

## 2026-07-12 — `just` interpolation cannot be nested inside bash `${...}` expansions; regex-based file tests cannot catch parse errors

*Summary:* The justfile shipped with `HOST_ADDR="${{ docker_host }#ssh://}"` in the `_host-ip` helper — `{{ }}` interpolation nested inside a bash parameter expansion. `just` parses `{{ }}` before the shell ever sees the line and rejects the stray `}`, so the entire file failed to parse: every recipe and even `just --list` errored. CI was green the whole time because the contract tests only regexed the justfile text for recipe names.

*Root cause:* Two template languages on one line. `just` performs `{{ }}` substitution at parse time; bash performs `${...}` at run time. Mixing them (`${{ param }#pattern}`) produces tokens neither parser accepts. The test suite validated the file's *contents* but never invoked its *parser*.

*Fix applied:* Assign the recipe parameter to a shell variable first, then apply bash string operations: `HOST_ADDR="{{ docker_host }}"` followed by `HOST_ADDR="${HOST_ADDR#ssh://}"`. Added `test_justfile_parses_with_just` (runs `just --list` via subprocess) and installed the pinned `just` binary in `Dockerfile.test` so CI enforces it.

*Prevention:* In justfile recipe bodies, always copy `{{ param }}` into a plain shell variable before applying any `${...}` expansion, quoting, or pattern stripping. Any file with its own parser (justfile, compose, workflow YAML) needs at least one test that runs the real parser — content regexes silently pass on syntactically dead files.

---

## 2026-07-11 — CD daemon retired; singleton `just deploy` is the only staging/prod path (ADR-0016)

*Summary:* The CD daemon (`src/cd/`, `Dockerfile.cd-daemon`, `scripts/gen-env.sh`) was retired in full. The multi-version Traefik staging shape (`docker-compose.staging.yml`, `staging-up.md`, `staging-down.md`, `VERSION_SLUG` routing) was retired at the same time. Both are replaced by `just deploy <env> <tag>` backed by `docker-compose.deploy.yml` — a singleton overlay that publishes master on `${MASTER_PORT:-8080}:8080` and pins the image by digest. The `docker-compose.override.yml` was renamed to `docker-compose.dev.yml` so Compose's auto-merge no longer applies. A `.env` at repo root (loaded by `set dotenv-load` in the justfile) is now the single source for per-machine configuration.

*Root cause (why this happened):* Two staging topologies (multi-version Traefik UAT + singleton CD-daemon) coexisted with separate overlay files, separate `.env` generators, separate runbooks, and different variable sets. Issue #245 asked for `just deploy <env> <tag>` as a single entry point, which forced the choice: collapse the shapes or maintain three parallel deploy paths. ADR-0016 accepted the serialized RC UAT tradeoff in exchange for a single shape, single overlay, single command.

*Fix applied:* Justfile at repo root with all ops recipes (`dev-up`, `dev-down`, `deploy`, `undeploy`, `status`, `logs`, `shell`, `test`, `post-merge-cleanup`). New runbooks `deploy.md` and `undeploy.md` replace `staging-up.md` and `staging-down.md`. Dev-shape `.sre/*.sh` scripts are now one-release-cycle `exec just <recipe>` wrappers. Rollback is `just deploy <env> <previous-tag>`.

*Prevention / lesson for future maintainers:* When two deploy paths target the same host and container, they will fight each other — the daemon rolls back what the human just deployed. The presence of a CD daemon alongside an explicit deploy command requires a hard "either/or per host" guard that adds its own operational rules. If you feel the pull to add automation back around `just deploy` (polling, webhook trigger, etc.), do it as a thin caller of `just deploy` rather than a separate deploy system.

---

## 2026-07-11 — Mermaid sequence diagrams: semicolons inside message text break GitHub rendering

*Summary:* Mermaid sequence diagram syntax treats `;` as a statement terminator. A semicolon appearing inside a message label (the text after `->>`) terminates the Mermaid statement mid-label and causes the entire diagram to fail to render on GitHub (blank diagram or parse error). This is silent — no warning is shown in the Markdown preview.

*Root cause:* Mermaid's lexer does not distinguish between `;` in string context and `;` as a statement terminator. There is no string-escaping mechanism for this character in message text.

*Fix applied:* Rewrote all message text in sequence diagrams to avoid semicolons. Used conjunctions ("and", "then") or restructured the sentence to avoid the character entirely.

*Prevention:* Never include `;` in mermaid sequence diagram message text (the part after `->>`, `-->>`, `->`, `->`). Audit any mermaid diagram that fails to render on GitHub by checking for semicolons in message labels first.

---

## 2026-05-18 — Agent self-destruct via `_kill_proc_tree` + `MagicMock().__int__() == 1` in under-mocked tests

*Summary:* The recurring SIGKILL of `codex-agent-e6d8e527-…` is the agent killing itself. The user uses workspace `e6d8e527` for AI-assisted development on the codex-slack project. When the LLM (claude-code/codex CLI) is prompted to run the agent's own test suite (`python -m pytest tests/agent/test_mqtt_loop.py`), pytest executes `test_run_claude_timeout` or `test_run_codex_turn_failed_is_error`. Both tests create a bare `proc = MagicMock()` and patch `subprocess.Popen` to return it, but **do not** patch `os.killpg`. When `_run_claude`/`_run_codex` hits the timeout/error branch, it calls `_kill_proc_tree(proc)` → `os.killpg(proc.pid, SIGKILL)`. `proc.pid` is a MagicMock; the C extension converts it to int via `MagicMock().__int__()`, which **returns 1 by default**. So the syscall becomes `killpg(1, SIGKILL)` → `kill(-1, SIGKILL)`, which broadcasts SIGKILL to every process the caller can signal in its PID namespace. Inside the container that's the entire agent process tree (agent main, claude CLI, bash, pytest itself). tini (PID 1) sees its child gone and exits with `exitCode=137`. Docker's `unless-stopped` policy bounces the container; rc6's `_active_procs` replay surfaces it as `agent-killed`.

*Root cause discovery:* Auditd (installed 2026-05-18 ~01:50 UTC as `key="sigkill"`) captured the syscall for the 07:00:11 UTC incident. PROCTITLE decoded to `python -m pytest tests/agent/test_mqtt_loop.py -x --tb=short`, `comm="python" exe="/usr/local/bin/python3.11" subj=docker-default a0=ffffffff a1=9`. `a0=ffffffff` (= -1 in pid_t) corresponds to `kill(-1, 9)`, which is `killpg(1, 9)` per glibc. The agent codebase has exactly one `os.killpg` call site (`src/agent/mqtt_loop.py:65`), and reproducing locally confirmed `int(MagicMock())` returns 1.

*Why every earlier hypothesis missed it:* Master code was searched exhaustively for kill paths (`pause_agent`, `stop_agent`, `remove(force=True)`) — all ruled out by dockerd-journal semantics (would have shown `manualRestart=true` or container-ID change). Host-side killers were ruled out (no auditd entries from host context, no oomd, no security agents, no host-level cgroup pressure). OOM was ruled out for every kill. The "master restart fixed it" observation was coincidence: the user simply hadn't asked the LLM to run the tests for ~4 hours after the restart; the bug recurred the moment the LLM ran pytest again at 07:00 UTC. The smoking gun only became visible when auditd captured the syscall record with PROCTITLE.

*Fix applied (v4.15-rc9, this commit):*
- **Defensive guard** in `_kill_proc_tree` (`src/agent/mqtt_loop.py:58`): refuses any `pgid <= 1` and logs `agent.kill_proc_tree_refused_unsafe_pgid pgid=N`. Legitimate subprocess pgids in a tini container are always >= 2; pgid=0 (caller's group) or pgid=1 (init/tini) can only be self-destruct. This guard would have prevented the entire incident class — including the original prod incident, the cluster of 6 kills, and the recurrence at 07:00.
- **Test fixes** in `tests/agent/test_mqtt_loop.py`: `test_run_claude_timeout`, `test_run_codex_turn_failed_is_error`, and `test_publish_interrupted_all` now (a) set `proc.pid = 999999` explicitly (safe sentinel that passes the guard) and (b) patch `src.agent.mqtt_loop.os.killpg` (defense in depth — if the safe pid is missed, no real syscall fires).
- **New tests** validating the guard: `test_kill_proc_tree_refuses_pgid_1`, `test_kill_proc_tree_refuses_pgid_0`, `test_kill_proc_tree_refuses_magicmock_pid`, `test_kill_proc_tree_kills_legitimate_pgid`.

*Prevention:* The `MagicMock().__int__() == 1` gotcha is general — any code that integer-converts a mock attribute can hit it. Whenever a test mocks a subprocess-like object and the production code-under-test passes `proc.pid` (or any int-typed mock attr) into a syscall, either set the attr explicitly or patch the syscall. The guard in `_kill_proc_tree` is the structural fix; the test patterns above are the disciplined approach for future tests. *Side note:* anyone who has ever run these tests locally has issued `kill(-1, 9)` on their machine — on Linux this kills processes owned by the user; on macOS the behaviour is the same. The bug was always there; it only became visible when prod's LLM started running the tests inside a container where the blast radius was the whole container.

---

## 2026-05-18 — Second SIGKILL of agent container on same workspace; pre-flight signal handler added to distinguish SIGTERM-escalation vs. direct SIGKILL

*Summary:* Prod message `587031aa` in topic `7c4f67e9` (same workspace `e6d8e527` as the 2026-05-17 cbc02192 incident) was cut off mid-response at 00:56:00 UTC. v4.15-rc6 worked as designed: the agent self-labeled the message `interrupt_reason=agent-killed`, master log carried `agent.startup_inherited_active count=2 message_ids=[ad22b3cc-…, 587031aa-…]`, and the dockerd journal confirmed `exitCode=137 manualRestart=false`. All ruleouts from the runbook §2 Steps 1–6 came back clean (no OOM, no master `idle_stop`, no CD deploy, no other container restart in the same minute, no `item.started` without matching `item.completed` in the transcript). The kill happened ~57 s after a healthy `agent.pong … alive=True` at 00:55:03 — no exception, no warning, no shutdown trace.

*Root cause:* Same as 2026-05-17 — unidentified external SIGKILL. Two incidents in 24 h on the same workspace is a pattern, not coincidence. Reviewed `docker-compose.staging.yml` (the file used in prod): master is capped at `memory: 1g cpus: 1.0`; mosquitto at `128m / 0.25`; **agent containers have no resource limits at all** because they're spawned imperatively by `src/master/agent_runner.py:spawn_agent` with no `mem_limit` argument. That rules out cgroup-OOM on the agent (host kernel log also clean).

*Fix applied:*
- **v4.15-rc7** — `src/agent/main.py` now installs a pre-flight diagnostic signal handler for SIGTERM/SIGINT/SIGHUP/SIGQUIT before `run_worker` is reached. Each captured signal logs `agent.signal_received signum=N name=<NAME> phase=pre-mqtt-loop` immediately, then raises `SystemExit(128+signum)`. The MQTT loop's existing `_sigterm_handler` (which also publishes interrupt events) replaces this in-place once it registers. Tests in `tests/agent/test_main.py` verify all four signals are wired, unknown signums don't crash the handler, unsupported signals on the platform are swallowed, and `main()` installs the handler before `run_worker`.
- **Runbook §2 Step 7** updated: now distinguishes "signal was delivered to Python" (`agent.signal_received` present → hunt the SIGTERM source) from "Python never got a chance" (line absent → direct SIGKILL or signal-to-tini-PID-1). Renamed the old "things that bypass" content to §2 Step 8.

*Prevention:* The next incident of this shape will tell us *which* of three branches it's on: (a) Python saw SIGTERM and was escalated by tini, (b) Python saw a non-SIGTERM signal, or (c) Python saw nothing (direct SIGKILL or signal to PID 1). Each branch has a different next-step investigation in the updated runbook. Open questions for follow-up if the pattern continues:
- ~~Should agent containers carry an explicit `mem_limit` so future OOMs are *visible*?~~ Done in v4.15-rc8 (see fix below).
- Should we bump tini's `stop_grace_period` (currently default 10 s) so a legitimate SIGTERM has time for the Python shutdown handler to run to completion before tini escalates?

*Host-side investigation summary (2026-05-18 evening):* Both incident windows were swept across full systemd journal, containerd log, audit log (auditd not installed at the time), systemd-oomd (not installed), cron+at+systemd-timers, SSH/auth log, security/monitoring agents (none installed), dmesg, and cgroup scope events. **Findings:** (1) only the `e6d8e527` agent container restarted in either kill minute — no other agent or service was affected, ruling out host-wide killers; (2) the only scheduled job near either window is the hourly `docker system prune -af` cron, which doesn't touch running containers; (3) SSH login from `10.10.10.222` at 2026-05-17 08:48:51 was the operator (panda's laptop) reactively checking after the kill, not causative; (4) systemd scope deactivation (`docker-<id>.scope: Deactivated successfully.`) is *responsive*, triggered by containerd's `task-delete` event after the in-container process already died — not a sign of systemd killing the container. The kill chain we see is: in-container PID 1 (or process group) exits with signal 9 → containerd shim disconnects → dockerd applies restart policy → systemd cleans up the cgroup scope. Origin of the SIGKILL is *inside* the container's PID namespace and invisible to dockerd journal alone.

*Auditd installed on prod (2026-05-18 ~01:50 UTC) as diagnostic instrumentation:* Package `auditd` installed via apt (Ubuntu 24.04). Persistent rule file at `/etc/audit/rules.d/50-sigkill.rules` captures every `kill(*, SIGKILL)`, `tkill(*, SIGKILL)`, `tgkill(*, *, SIGKILL)` syscall on the host with tag `key="sigkill"`. Smoke-tested with `bash` builtin kill and `/usr/bin/kill`; both captured with `comm`, `exe`, `pid`, `auid`, target PID. Reliable lookup is `grep 'key="sigkill"' /var/log/audit/audit.log` (the canonical `ausearch -k sigkill` returns no matches on this host, possibly a `rules.d` indexing quirk). Retention is 8 MB × 5 files = 40 MB, ample for the low-volume rule. Runbook §2 Step 8 documents the post-incident query path. *Caveat:* the rule traces `kill` / `tkill` / `tgkill` syscalls only — it does **not** catch process termination via `cgroup.kill` writes (Linux 5.14+ cgroup v2 kill-the-cgroup mechanism), eBPF kill helpers, or kernel-internal kills outside the audited syscall path. Step 9 of the runbook covers those.

*Open question about workspace specificity:* Both incidents targeted the same workspace, `e6d8e527`. Worth probing once the next kill happens with audit instrumentation in place — if `comm=python` or `comm=tini` show up as targets (target = `a0`) but no `comm=<killer>` syscall pair exists, the kill is bypassing the audited syscall and we need Step 9 hypotheses (cgroup.kill, eBPF, kernel). If a real killer comm shows up, the investigation collapses immediately.

*Agent container memory limit added (v4.15-rc8):* `src/master/agent_runner.spawn_agent` now accepts a `mem_limit` parameter; `MasterSettings.agent_mem_limit` reads `MASTER_AGENT_MEM_LIMIT` env (default `"1g"`; empty string disables). All three call sites (`main.py:respawn`, `workspaces.py:create_workspace`, `workspaces.py:restart_agent`) pass it. Three reasons: (1) makes future OOM kills *visible* — `docker inspect OOMKilled=true` will be set when the cgroup limit is hit, where previously an unlimited container could blow up host memory without leaving the diagnostic fingerprint; (2) prevents one runaway agent from starving master/mosquitto on a small host (prod has 3.8 GiB total); (3) the 1g default fits ~2 agents alongside master (1g) and mosquitto (128m) on the current prod host class, and idle agents currently use only 22–46 MiB so the limit has plenty of headroom. *Deploy note:* default takes effect on next agent respawn after master picks up the new image. To raise (e.g., for heavy git/LLM workloads), set `MASTER_AGENT_MEM_LIMIT=2g` in the master container's env. *(Correction 2026-12-14: until the fix below, `just deploy` had no way to do this — see the 2026-12-14 entry.)* To disable (revert to no limit), set `MASTER_AGENT_MEM_LIMIT=""`.

*2026-05-18 evening kill cluster — master restart was the cutoff, root cause not identified:* User deployed rc8 master at `02:22:23 UTC`. Before that point, the e6d8e527 agent container had been SIGKILL'd **six times in 2 h 26 min** — at 00:56:01, 01:11:18, 01:29:30, 01:30:40, 01:32:25, 02:22:07. All six matched the same dockerd pattern: same container ID (`0f5610519130…`), `exitCode=137`, `manualRestart=false`, `restartCount++`, no OOM (kernel and dockerd journals clean for every window, `OOMKilled=false`). After rc8 master came up at 02:22:23, **zero kills**. The agent container was **not** upgraded — `respawn_skip ... reason=already_running` was logged by rc8 master at 02:22:25, so the existing agent kept running on the rc6 image without `mem_limit`. That rules out `mem_limit` (rc8's only behavioural code change) as the cause: it never applied to this agent. The fix is therefore the master process restart (in-memory state reset), not the code change.

*Searches that ruled out master code paths:* `pause_agent` (uses `container.stop()` → dockerd records as deliberate stop → policy does **not** restart for `unless-stopped`) — doesn't match. `stop_agent` and `spawn_agent`'s pre-cleanup (use `containers.get(name).remove(force=True)` → destroys container → next start would be a NEW container ID) — doesn't match (all 6 kills had the same container ID). `start_agent_if_stopped` only acts on already-stopped containers. `refresh_auth` does `container.exec_run(["gh","auth","setup-git"])`, not a kill. No call to `container.kill`, `client.api.kill`, `client.api.signal` exists anywhere in `src/master/`. So master code cannot have directly killed the agent in a way that matches the observed dockerd-journal pattern. The kill came from **inside the container's PID namespace**, but old master logs were purged when rc8 replaced its container (default `json-file` log driver), so we can't see what master was doing in the 60 s before each kill.

*Working hypothesis:* Old master's in-memory state (most plausibly its MQTT client state — subscriptions, pending pings, in-flight prompts) was corrupted, causing it to send the agent something that triggered an in-container fatality — either a fatal codex CLI command, a self-kill via Python subprocess management race, or a flood of duplicate prompts/cancels driving the agent into a crash. The agent log around the kill windows shows repeated `git worktree add` failures (exit 128) which would not normally be fatal but could be a symptom of a tight-loop state. The cluster pattern (kills spacing tightened from ~25 min to ~1 min) is consistent with master state degrading over time. Master restart cleared the state and the symptom stopped. **Not proven** — only the next incident, with auditd now running, will tell us which process inside the container is being killed and by whom.

*Decision:* Wait for the next incident rather than try to reproduce or add speculative defensive logging. The auditd `key="sigkill"` lookup (runbook §2 Step 8), the rc7 `agent.signal_received` log line, and `docker inspect OOMKilled` will together pin the root cause once we have a fresh data point. Open follow-up if recurrence is slow or never: switch dockerd log driver to journald so the next master replacement doesn't lose evidence again.

---

## 2026-05-17 — Agent container SIGKILL'd mid-stream surfaces as `ping-timeout` with no diagnostic

*Summary:* Prod message `cbc02192` in topic `7c4f67e9` was cut off mid-response. Master labeled it `interrupt_reason=ping-timeout`, which read as "agent unresponsive" — misleading. The actual sequence: agent container was SIGKILL'd at 08:48:03 while codex was running `git worktree add origin/pr/219`, Docker's `restart: unless-stopped` policy bounced it ~1s later, master pinged the fresh agent 4s after that, the new agent had no record of the message (in-memory `_active_procs` is empty), so it returned `alive=False`. None of the existing interrupt paths (SIGTERM handler, master `stop_agent`, container-gone detection) fit, because SIGKILL bypasses Python entirely and the container *was* running by the time master checked.

*Root cause:* Two compounding gaps.
1. **Visibility:** `docker inspect` reports the post-restart `ExitCode=0` regardless of what killed the previous run. The ground-truth `exitCode=137` only appears in `journalctl -u docker`. Operators tracking through `docker inspect` will be misled into ruling out a kill.
2. **Recovery:** `_active_procs` was Python-memory-only. SIGKILL → restart-policy bounce loses the entire in-flight set with no signal to master beyond an opaque `alive=False`.

*Fix applied:*
- **v4.15-rc5 (`f36eee3`)** — `LOGGER.exception` in the `except Exception` branches of `_stream_claude_once` / `_stream_codex_once` carrying `pid`, `returncode`, `chunks`, `exc_type`, `exc`, `stderr_tail[-500:]`. Non-zero proc exits now emit `agent.*_subprocess_nonzero_exit` even when partial output was produced. `agent.llm_done`/`agent.codex_done` now include `message_id`/`pid`/`returncode`. `agent.pong … alive=False` now includes `active_procs_size`.
- **v4.15-rc6 (`8b5fa1d`)** — Atomic snapshot of `_active_contexts` written to `/tmp/master-agent/active_procs.json` on every mutation under `_active_procs_lock`. On agent startup (`_on_connect` after subscribe), `_publish_inherited_interrupts` reads the snapshot and emits `(message interrupted)` with new `interrupt_reason=agent-killed` for every leftover entry, then unlinks the file. SIGTERM handler (`_publish_interrupted_all`) also clears the file so a clean stop+restart doesn't double-publish. UI badge added for `agent-killed`.
- **Runbook** — `docs/guides/runbooks/agent-message-cutoff.md` documents the §1–§4 decision tree.

*Prevention:* Two angles.
1. Future incidents of the same shape now self-label as `agent-killed` and leave a marker (`agent.startup_inherited_active`) in the agent log. That's enough to confirm a SIGKILL+restart vs. other interrupt modes without paging the host journal.
2. The kill *source* was never positively identified for the 2026-05-17 case — ruled out kernel OOM, master stop_agent, CD daemon, host-wide event, cron. Most plausible remaining hypothesis is tini's SIGTERM→SIGKILL escalation, but no SIGTERM source was located either. If the same pattern recurs with the new logs in place, the additional context (which message_ids, what codex was doing per the transcript, exact dockerd journal line) should narrow it.

---

## 2026-05-09 — Codex CLI API is not documented; must be inferred from the binary

*Summary:* The `@openai/codex` CLI surface changed between the npm-published JS wrapper and the actual Rust binary it vendors. Documentation online (and model training data) describes the old JS-era flags (`--approval-mode full-auto`, `--output-format stream-json`) that no longer exist in the Rust binary shipped with v0.128.0. Using those flags causes silent failure with no output.

*Root cause:* The npm package (`@openai/codex`) is a thin JS launcher that spawns a vendored platform-specific Rust binary. The Rust binary has its own subcommand structure (`codex exec`) and flag set that is not published in any README or man page. The `--help` output is the only authoritative source.

*Fix applied:* Determined correct flags by running `codex exec --help` inside the container, then confirmed event type names by extracting strings from the Rust binary with `grep -oaE '[a-z]+\.[a-z_]+' <binary>`. Final correct invocation:
```
codex exec --json \
  --dangerously-bypass-approvals-and-sandbox \
  -s danger-full-access \
  --ephemeral \
  -o <tempfile> \
  [-m <model>] \
  <prompt>
```
Output events are JSONL on stdout. The canonical final-output field is `turn.completed.output_text` (with `last_message` as fallback). The `-o <tempfile>` flag writes the final answer to a file, which is more reliable than parsing stdout when the process exits quickly.

*Prevention:* When integrating any CLI tool whose npm package is a wrapper around a native binary, always run `<binary> --help` directly rather than reading the npm README. Check flag existence before writing code — assume nothing is backward-compatible across major rewrites.

---

## 2026-05-08 — SRE workflow fully onboarded and validated

*Summary:* The SRE subagent completed end-to-end onboarding of the containerized dev/test/staging workflow. All infrastructure files are in place, documented, and validated. Remote Docker support verified with DOCKER_HOST and DOCKER_GID environment variable handling. No blocking issues found.

*Root cause:* N/A — this is a successful validation of existing infrastructure set up in prior audit.

*Fix applied:* Enhanced three SRE scripts (env-up.sh, env-down.sh, test.sh) with explicit documentation of required environment variables (DOCKER_HOST, DOCKER_GID). Added defensive warning in test.sh when remote Docker is used without DOCKER_GID.

*Prevention:* The enhanced script documentation ensures operators understand the dependency chain: when DOCKER_HOST is set to an SSH URL, DOCKER_GID must also be set so the compose file can map permissions correctly via the docker group. The warning prevents silent failures and permission errors in container startup.

**Validated components:**
- All .sre/ scripts present and executable (env-up.sh, env-down.sh, test.sh, setup-repo-protection.sh)
- Production Dockerfile hardened (non-root user, HEALTHCHECK, pinned base image)
- Dev/test Dockerfiles configured for live-reload and containerized testing
- Three compose files (base, override, ci) with correct topology and no :latest tags in prod
- Complete documentation: guides, onboarding summary, decision records, lessons-learned
- Remote Docker support with proper group_add and fallback defaults
- Secrets handling via .env.local (per-branch, gitignored)
- Test infrastructure ready (docker-compose.ci.yml + Dockerfile.test)

---

## 2026-05-05 — CD daemon fails with `ModuleNotFoundError: No module named 'src'`

*Summary:* The CD daemon container started with `/usr/local/bin/python: Error while finding module specification for 'src.cd.main' (ModuleNotFoundError: No module named 'src')` immediately on startup.

*Root cause:* `docker-compose.cd-daemon.example.yml` mounted the host project directory directly over `/opt/codex-slack` — the same path where the image bakes in the `src/` package. The volume mount shadowed the entire directory, hiding `src/` from Python's module search path.

*Fix applied:* Changed the volume mount target from `/opt/codex-slack` to `/opt/codex-slack-host`, and updated the defaults for `CD_COMPOSE_FILE`, `CD_ENV_FILE`, and `CD_STATE_FILE` to point to the new mount path. Also updated the image variable from `MASTER_RUNTIME_IMAGE` to `CD_DAEMON_IMAGE` (with fallback) to align with the operator's `.env` convention.

*Prevention:* When a container mounts an external directory over a path that also contains baked-in code (`COPY … ./src`), the code is silently hidden. Always mount external config/data to a path that does not overlap with the image's working directory.

---

## 2026-05-02 — v3 bug triage: three bugs fixed

*Summary:* Bug triage of pre-v3 issues against the v3 codebase revealed three actionable bugs: (A) `Dockerfile.agent-minimal` was missing the `/home/appuser/.claude` pre-creation fix applied to `Dockerfile`, causing agent session volumes to be root-owned and unwritable; (B) `_respawn_agents` in `main.py` was respawning archived workspace containers on master restart; (C) `send_message` in `messages.py` accepted messages to archived workspaces/topics whose containers had already been stopped.

*Root cause:* (A) A targeted fix was applied to one Dockerfile but not the other. (B)(C) Archived-at filtering was added for workspace CRUD but not carried through to `_respawn_agents` or `send_message`.

*Fix applied:* Added `mkdir -p /home/appuser/.claude` to `Dockerfile.agent-minimal`; added `AND archived_at IS NULL` guards to `_respawn_agents` SQL and both workspace/topic lookups in `send_message`.

*Prevention:* When a soft-delete pattern (`archived_at`) is added, audit every query that touches the affected tables to ensure the filter is applied everywhere — not just in the CRUD layer.

---

## 2026-05-05 — Multiple final responses from Claude CLI were silently dropped

*Summary:* When the Claude CLI produces more than one `result` event in a single run (e.g. a main response followed by a background-task completion notification), the frontend only showed the last one. The first response was silently discarded.

*Root cause:* `_run_claude_once` in `src/agent/mqtt_loop.py` assigned `output = event.get("result")` inside the `result`-event loop, overwriting on each iteration. Only the final result event's text survived.

*Fix applied:* Changed to collect all result texts into a list (`outputs`) and join them with `"\n\n---\n\n"` after the loop. Also changed `is_error` to accumulate with `or` so any error in any turn is preserved.

*Prevention:* When iterating over a stream of events and extracting a single value, check whether multiple occurrences of the target event type are possible. If so, accumulate rather than overwrite.

---

## 2026-05-02 — `--verbose` required for stream-json `result` event (v3 slices 3–4)

*Summary:* The claude-code agent returned `(no output)` for all LLM turns, and no `session_id` was ever stored in the `sessions` table. Agent responses appeared empty in the UI.

*Root cause:* `claude --output-format stream-json` without `--verbose` does not emit the `result` event, which is the only event that carries `result`/`last_response` and `session_id`. The required flag combination is `--print --verbose --output-format stream-json`.

*Fix applied:* Updated `_run_claude_once` in `src/agent/mqtt_loop.py` to always include `--print --verbose --output-format stream-json`.

*Prevention:* When using `stream-json` output format with the claude CLI, always include `--verbose`. Document this in the config reference under agent LLM CLI invocations.

---

## 2026-05-02 — Claude session volume ownership on first container start (v3 slice 5)

*Summary:* Agent container failed at startup with permission errors accessing `/home/appuser/.claude` on fresh deployments.

*Root cause:* The named Docker volume `codex-claude-{workspace_id}` is created by the Docker daemon owned by `root`. The agent container runs as `appuser` (UID 1000). The volume mount shadows the image-layer directory, exposing the root-owned volume directory instead of the `appuser`-owned one.

*Fix applied:* Changed the Dockerfile so `chown -R appuser:appuser /home/appuser/.claude` happens as root before the `USER appuser` switch. The volume inherits the correct ownership on first use.

*Prevention:* When mounting a named volume over a directory that the container process must own, ensure `RUN chown` happens as root in the Dockerfile before the `USER` switch.

---

## 2026-05-02 — Expired Claude sessions must auto-retry without `--resume` (v3 slices 6–7)

*Summary:* After a master restart or a long idle period, the agent failed all prompts in a topic with `No conversation found with session ID`.

*Root cause:* Claude Code expires sessions after inactivity. The `sessions` table retained the old `llm_session_id`, and the agent always passed `--resume` if a session ID was present.

*Fix applied:* `_run_claude` in `src/agent/mqtt_loop.py` inspects output for `No conversation found with session ID`. If found and `--resume` was used, it retries without `--resume`. The new session ID is published in the response payload and master updates the `sessions` table.

*Prevention:* Never assume a stored LLM session ID is still valid. Always implement an expired-session retry path for resumable LLM CLIs.

---

## 2026-05-02 — Soft-delete `archived_at IS NULL` filter must be applied consistently (v3 slices 10–12)

*Summary:* Queries returned archived workspaces or topics in active-only contexts (workspace list, topic create workspace check, respawn loop).

*Root cause:* The `archived_at` column was added incrementally and was not applied to every query that should filter on active records.

*Fix applied:* Audited all SQL in `workspaces.py`, `topics.py`, `messages.py`, `agents.py`, and `main.py`. Added `AND archived_at IS NULL` consistently to all active-record lookups. Added `_fetch_workspace_any` (no archived filter) for read paths that must work on both active and archived records.

*Prevention:* When adding a soft-delete column, apply `IS NULL` filters to all affected queries in the same commit. Code-review soft-delete migrations specifically for missed WHERE clauses.

---

## 2026-05-02 — Container vs. volume naming convention (v3 slice 5)

*Summary:* Early docs used `codex-claude-{workspace_id}` for both the container name and the Claude volume. The implementation uses different prefixes.

*Root cause:* Design doc was written before implementation. The naming diverged during coding.

*Fix applied:* Clarified in all docs:
- Container name: `codex-agent-{workspace_id}` (from `agent_runner.container_name()`)
- Claude session volume: `codex-claude-{workspace_id}` → `/home/appuser/.claude`

*Prevention:* Verify naming against `agent_runner.py` before writing operational docs.

---

## 2026-05-02 — Documentation was stale across all v3 slices (v3 slice 12 doc pass)

*Summary:* `docs/references/api.md`, `docs/references/config.md`, `docs/guides/onboarding.md`, `docs/manuals/ops-manual.md`, `docs/manuals/user-manual.md`, `docs/guides/runbooks/master-agent.md`, and the design/ADR docs all described the pre-v3 Slack/Discord bot architecture or early v3 design proposals.

*Root cause:* Documentation was not updated during slice development; the doc-writer pass was deferred to slice 12.

*Fix applied:* Full documentation rewrite in slice 12 based on source code verification.

*Prevention:* Each slice should include a documentation sub-task updating the directly affected reference pages before the PR merges.

---

## 2026-05-05 — Vendor MIME subtype dots produce multi-dot extensions in filename generation

*Summary:* When generating filenames for clipboard-pasted images, vendor MIME types such as `image/vnd.microsoft.icon` contain dots in the subtype. A naive regex that includes `.` in its character class (e.g. `[a-z0-9.+-]+`) extracts the entire subtype including dots, producing malformed extensions like `.vnd.microsoft.icon` instead of falling back to a safe default.

*Root cause:* The `mimeToExt` fallback regex in the paste-image handler originally used `[a-z0-9.+-]+` for the subtype portion, which allowed dot characters through and incorporated them directly into the generated filename extension.

*Fix applied:* Removed `.` from the regex character class, changing it to `[a-z0-9+-]+`. Subtypes containing dots no longer match, causing the function to fall back to `'png'` as the safe default extension.

*Prevention:* When extracting file extensions from MIME type subtypes, restrict the character class to `[a-z0-9+-]` (no dots). Vendor MIME types with dotted subtypes should not produce dotted extensions — always fall back to a sensible default for unrecognised subtypes.

---

## 2026-05-05 — CD daemon fails with `No module named 'src'` because volume mount shadows baked source

*Summary:* `docker compose -f docker-compose.cd-daemon.example.yml up -d` caused the daemon to crash immediately with `ModuleNotFoundError: No module named 'src'`. The image appeared to build correctly.

*Root cause:* `Dockerfile.cd-daemon` copied `src/` into `/opt/codex-slack/src/` and set `WORKDIR /opt/codex-slack`. The compose file mounts `${MASTER_PROJECT_DIR:-.}` over `/opt/codex-slack`. This volume mount shadows everything baked into that path, including the `src/` package, so Python cannot find the module at runtime.

*Fix applied:* Moved the `COPY` targets in `Dockerfile.cd-daemon` to `/app/src/` (outside the volume mount point) and added `ENV PYTHONPATH=/app`. `WORKDIR` remains `/opt/codex-slack` so compose commands still resolve paths relative to the project root.

*Prevention:* Never bake application source into a path that is volume-mounted at runtime. Use a dedicated source directory (`/app`, `/usr/local/lib/<name>`, etc.) that is disjoint from any host-mounted paths, and expose it via `PYTHONPATH` or an install step.

---

## 2026-05-05 — Production /health reports RC tag, not release tag

*Summary:* After a release promotion, production containers report a version string like `v4.0-rc3` in `/health` and startup logs, not `v4.0`. On-call responders initially suspected a bad deploy.

*Root cause:* `promote-release.yml` promotes a build to production by retagging the RC image without rebuilding it. The `APP_VERSION` environment variable is baked at RC build time, so the running container retains the RC string regardless of the Docker image tag it was launched from.

*Fix applied:* This is intentional behaviour, not a bug. Rebuilding on promote would break the "bit-identical to UAT-approved RC" invariant. The ops manual (`docs/manuals/ops-manual.md`, Version display section) now documents this explicitly.

*Prevention:* When triaging an incident, a `version` field ending in `-rc<N>` in production is expected and does not indicate a misdeployment. The RC string identifies which UAT-approved build is running. Check `promote-release.yml` history to confirm which RC was promoted if a cross-reference is needed.

---

## 2026-05-05 — 5-minute master image build: Debian npm bloat + missing GHA cache scopes

*Summary:* The `build-rc.yml` master image build took ~5 minutes per run. The dominant bottleneck was a 62-second `apt-get install nodejs npm` step caused by the Debian `npm` metapackage pulling in ~200 extraneous packages (webpack, eslint, babel, and the full Debian node ecosystem). Secondary issues were absent GHA cache scopes (causing `build-rc.yml` and `ci-pr.yml` to overwrite each other's layer caches) and sequential master + agent-minimal builds in `build-rc.yml` that could run in parallel.

*Root cause:* The Debian `npm` package has deep dependency chains into the Debian-packaged node ecosystem. Installing `nodejs npm` via apt on Debian trixie installs hundreds of unneeded packages. Without explicit `scope=` parameters on `type=gha` cache entries, all workflows share one undifferentiated cache bucket; a push from `build-rc.yml` evicts layers written by `ci-pr.yml` and vice versa.

*Fix applied:* (1) Both `Dockerfile` and `Dockerfile.agent-minimal` now install Node 20 from NodeSource (`curl -fsSL https://deb.nodesource.com/setup_20.x | bash -` followed by `apt-get install nodejs`). The NodeSource `nodejs` package bundles npm — the separate `npm` apt package is removed. (2) All `cache-from` and `cache-to` entries in every docker-related workflow now carry explicit scopes: `scope=master` for the master image and `scope=agent-minimal` for the agent-minimal image. (3) `build-rc.yml` was restructured from one sequential job into three parallel-friendly jobs (`build-master`, `build-cd-daemon`, `build-agent-minimal`, `summary`) so all images build and push simultaneously.

*Prevention:* Never install Node.js via the Debian `nodejs`/`npm` apt packages in a lean Docker image — use NodeSource or a similar vendor-maintained binary distribution. Always add explicit `scope=` to GHA cache entries when more than one workflow writes to the same cache type. When two independent Docker image builds appear in the same workflow job, split them into separate jobs to exploit parallel runners.

---

## 2026-05-06 — Agent containers spawned on wrong network when Docker project name differs from default

*Summary:* Agent containers started by the master were unreachable from the MQTT broker (mosquitto) and from each other. The agents would connect to `localhost:1883` and immediately fail with `Connection refused`.

*Root cause:* `MASTER_AGENT_NETWORK` defaults to `codex-slack_internal` — a network name derived from the Compose project name `codex-slack`. When the project is started with a custom project name (e.g. `docker compose -p myproject up`) or the working directory slug differs, Docker creates a network named `myproject_internal` instead. Agent containers attached to the wrong network are isolated from the broker.

*Fix applied:* Set `MASTER_AGENT_NETWORK` explicitly in `.env` to match the actual network name created by Compose (visible via `docker network ls`). Alternatively, pin the Compose project name with `COMPOSE_PROJECT_NAME=codex-slack` in `.env` so the default network name is always predictable.

*Prevention:* When the default value of `MASTER_AGENT_NETWORK` is derived from a Compose project name, document that the value must match the actual network created by `docker compose`. Always verify with `docker network inspect <network>` that agent containers and the broker share the same network before debugging connectivity further.

---

## 2026-05-06 — Docker socket on macOS is root:root; master container needs group_add or socket override

*Summary:* The master container could not reach the Docker daemon on macOS (`docker.from_env()` raised `PermissionError: [Errno 13] Permission denied: '/var/run/docker.sock'`), preventing agent container spawn and stop.

*Root cause:* On macOS Docker Desktop, `/var/run/docker.sock` inside a container is owned by `root:root` with mode `0660`. The master image runs as `appuser` (UID 1000), which is not in the `root` group (GID 0). The result is a permission error on every Docker API call.

*Fix applied:* Added `group_add: ["0"]` (root GID) to the master service in the Compose file, or alternatively changed the socket bind-mount to the Docker Desktop user socket (`~/.docker/run/docker.sock`) where permissions are more permissive. The `group_add` approach is preferred because it does not depend on the socket path differing between Docker Desktop and Linux Docker.

*Prevention:* When a container needs access to the Docker socket on macOS, always add `group_add: ["0"]` to the Compose service definition, or use a socket proxy (e.g. `tecnativa/docker-socket-proxy`) to restrict permissions. Do not assume the socket is world-writable or that the running user's GID matches the socket GID.

---

## 2026-05-06 — pip deps baked as appuser make pytest unreachable to tini exec

*Summary:* The agent container's `tini` entrypoint could not exec `pytest` during test runs: `exec: "pytest": executable file not found in $PATH`. The package was installed, but only in `/home/appuser/.local/bin/`, which was not on `PATH` for the exec context.

*Root cause:* The Dockerfile ran `pip install --user` as `appuser`, placing pytest and other console-scripts into `/home/appuser/.local/bin/`. `tini` execs the command with the process environment, which at container startup includes `PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`. `/home/appuser/.local/bin` is not in that default PATH, so `tini` cannot find the script.

*Fix applied:* Added `ENV PATH="/home/appuser/.local/bin:${PATH}"` to the Dockerfile after the `USER appuser` line, ensuring the user-local bin directory is on PATH for both interactive shells and tini-exec'd commands.

*Prevention:* When installing Python packages with `pip install --user` as a non-root user in a Dockerfile, always add the user's `.local/bin` to `ENV PATH` explicitly. Alternatively, install into the system site-packages as root (remove `--user`), which avoids the PATH issue entirely at the cost of needing a `USER root` block during install.

---

## 2026-05-08 — SQLite `column = NULL` never matches; must use `IS NULL`

*Summary:* Event actions with `timing=None` (i.e. `topic_archived` and `topic_message_received` rows stored with `timing` as SQL NULL) were silently never dispatched when those events fired. No error was logged; the worker simply found zero matching rows for every event of those types.

*Root cause:* The `_handle_event` worker query used `AND timing=?` with a Python `None` value bound as the parameter. In SQLite, `NULL = NULL` evaluates to NULL (not TRUE), so the predicate `timing = NULL` never matches any row, even when the column value is NULL. The query returned an empty result set for all actions where `timing IS NULL`, regardless of whether the event type was correct.

*Fix applied:* Changed the WHERE clause to `AND (timing IS NULL OR timing=?)`. This correctly matches rows where `timing` is NULL (scheduler, archived, received actions) and rows where `timing` equals the event's timing value (before/after for `topic_message_sent`). The fix is in `src/master/event_dispatcher.py:_handle_event`.

*Prevention:* Never use `= NULL` or `!= NULL` in SQL. SQL NULL comparisons require `IS NULL` or `IS NOT NULL`. When a column is legitimately nullable and you need to match rows where it is null, always write `column IS NULL` or `(column IS NULL OR column = ?)`. Code review for any query that binds a Python `None` as a SQL parameter for a non-primary-key column should check whether the intent is an equality test (wrong for NULL) or an IS NULL test (correct).

---

## 2026-05-08 — Pydantic v2 default `None` collapses "omitted" and "explicit null" in PATCH bodies

*Summary:* The PATCH handler for event actions could not distinguish between a client omitting the `timing` field and a client explicitly sending `"timing": null`. Both appeared as `None` in the model, so a PATCH that only updated `staff_name` would silently reset `timing` to null, invalidating `topic_message_sent` rows that require a non-null `timing`.

*Root cause:* In Pydantic v2, a field declared as `timing: Literal["before","after"] | None = None` initialises to `None` whether the field is absent from the JSON body or present with a null value. The handler was reading `body.timing` directly, making it impossible to distinguish "client did not send this field" from "client explicitly nulled it".

*Fix applied:* Changed the PATCH handler to use `body.model_dump(exclude_unset=True)` to obtain only the fields actually present in the request body. The merged state is then constructed by layering the sent fields over the existing database row values, and the combined state is validated for field-combination consistency before the UPDATE. This ensures that omitted fields are never mutated and explicit nulls are applied only when the field was actually sent.

*Prevention:* In any Pydantic v2 PATCH endpoint where field omission and explicit null carry different semantics, always use `model_dump(exclude_unset=True)` to extract the sent fields. Do not read model attributes directly — they collapse the distinction. This pattern applies broadly to any partial-update endpoint.

---

## 2026-03-24 — docs/knowledge-base directory initialised

*Summary:* The project `CLAUDE.md` references [`docs/knowledge-base/lessons-learned.md`](lessons-learned.md) and [`docs/knowledge-base/faq.md`](faq.md) as required knowledge-persistence targets, but neither file nor the directory existed.

*Root cause:* The document layout was defined in v3.4 as a target structure; no initialisation step created the required stubs.

*Fix applied:* Created `docs/knowledge-base/`, `docs/guides/runbooks/`, `docs/references/`, and `docs/manuals/` with initial stub files during v3.4 doc-writer pass.

*Prevention:* When a new document layout is defined in CLAUDE.md, include a chore commit that scaffolds the required directories and stubs so agents can immediately write to them without a missing-file error.

---

## 2026-05-17 — Agent containers spawned without bot-entrypoint; ~/.claude never populated

*Summary:* `~/.claude/settings.json` was never copied into agent containers, so MCP config was missing at runtime. Agents started without any MCP servers registered.

*Root cause:* `agent_runner.py` called `containers.run()` without specifying the `entrypoint` parameter. When `MASTER_AGENT_BASE_IMAGE` is unset, the master image is used for agent containers; that image's `ENTRYPOINT` is `["/usr/bin/tini", "--"]` (no `bot-entrypoint`), so the startup script that copies `config/claude-global/` into `~/.claude/` never ran.

*Fix applied:* Added `entrypoint=["/usr/bin/tini", "--", "/usr/local/bin/bot-entrypoint"]` to `containers.run()` in `agent_runner.py`.

*Prevention:* Always specify `entrypoint` explicitly when spawning agent containers so the behaviour is independent of which image is used as the base.

---

## 2026-05-17 — MCP server command fails from project worktree cwd (`ModuleNotFoundError: No module named 'src'`)

*Summary:* `python -m src.notes_mcp` raised `ModuleNotFoundError: No module named 'src'` when Claude spawned the MCP server.

*Root cause:* Claude Code spawns MCP servers from the project worktree directory (not from `/opt/codex-slack`). The `src.notes_mcp` module is only resolvable when cwd is `/opt/codex-slack`. Additionally, the `env.PYTHONPATH` field in `settings.json` was never applied because Claude Code silently ignores `settings.json` validation failures in `--print` mode, so the workaround of setting `PYTHONPATH` there was ineffective.

*Fix applied:* (1) Changed the MCP command to a bash wrapper: `bash -c "cd /opt/codex-slack && exec python -m src.notes_mcp"`. (2) Created `config/notes-mcp.json` and passed it via `--mcp-config /opt/codex-slack/config/notes-mcp.json` in the claude invocation in `mqtt_loop.py` — `--mcp-config` is always honoured regardless of settings validation.

*Prevention:* Never rely on `settings.json` `mcpServers` in `--print` mode for MCP registration — use `--mcp-config` explicitly. Use absolute-path bash wrappers for servers whose modules live outside the project worktree cwd.

---

## 2026-05-18 — Three MCP/notes-server failure modes fixed together

*Summary:* A cluster of three distinct bugs caused `json.JSONDecodeError`, missing tools, and stale environment captures in the notes MCP server. All three were fixed in the `feat(notes-mcp)` series (PR #219).

### 1 — SPA catch-all returned 200 + HTML for unknown `/api/…` paths

*Root cause:* The `GET /{full_path:path}` catch-all route in `src/master/main.py` served `index.html` for every unmatched path — including `/api/…` paths that do not exist. MCP clients calling a non-existent endpoint received a `200 OK` with an HTML body, which then failed `json()` decode with a raw `json.JSONDecodeError` that had no hint about what went wrong.

*Fix applied:* Added a guard at the top of `spa_index`: if `full_path.startswith("api/")`, raise `HTTPException(404, "not found")` immediately. The SPA still handles all non-API routes normally.

*Prevention:* Any FastAPI app that serves a SPA catch-all must guard `/api/` paths explicitly, or an accidentally malformed API URL silently returns HTML to callers that expect JSON.

### 2 — Codex does not forward its process env to MCP stdio subprocesses

*Root cause:* Codex spawns MCP servers as stdio subprocesses. Unlike interactive shells, it does **not** automatically forward its own process environment. Module-level reads like `os.environ.get("WORKSPACE_ID")` in the MCP server therefore returned empty strings, causing API requests to route to a malformed URL.

*Fix applied:* Added `env_vars = ["WORKSPACE_ID", "MASTER_URL", "TOPIC_ID"]` to the `[mcp_servers.notes]` block in `config/codex-global/config.toml`. The `env_vars` key is the Codex-specific mechanism for explicitly copying named vars from the Codex process env into the subprocess env before exec.

*Prevention:* For any MCP server that needs runtime environment variables when run under Codex, list those vars in `env_vars` in `config.toml`. Do not assume the subprocess inherits the caller's environment. Claude interactive sessions use a bash wrapper that expands the variables inline (`WORKSPACE_ID=$WORKSPACE_ID exec python -m ...`).

### 3 — `alwaysLoad: true` captures env at startup, not at dispatch time

*Root cause:* `alwaysLoad: true` causes Codex/Claude to start the MCP server process once before any dispatch. Module-level code that reads `TOPIC_ID` (e.g. `_TID = os.environ.get("TOPIC_ID", "")`) captured the value at import time. When the same MCP process was reused across multiple topics, it always used the topic ID from the first session, silently operating on the wrong scope.

*Fix applied:* Removed the module-level `_TID` / `_T_BASE` variables and the conditional tool registration (`if _TID:`). All four topic tools (`list_topic_notes`, `create_topic_note`, `update_topic_note`, `delete_topic_note`) are now **always registered** and accept `topic_id` as an explicit first argument. The caller (the agent) is instructed to pass `$TOPIC_ID` at call time. The `_t_base(topic_id)` helper constructs the URL per-call.

*Prevention:* With `alwaysLoad: true`, treat the MCP server process as long-lived and session-agnostic. Never read per-session or per-dispatch values at module level. Push all session-context into explicit tool arguments instead.

---

## 2026-05-17 — MCP tools deferred by Tool Search, never loaded at session start

*Summary:* Even after the MCP server connected successfully, Claude reported `list_workspace_notes` as unavailable and did not use notes tools proactively.

*Root cause:* Claude Code v2.x defers MCP tools by default via Tool Search. Tools are not loaded into context at startup; Claude must explicitly search for them. Memory/notes tools need to be available proactively at session start, so deferral causes them to appear unavailable in practice.

*Fix applied:* Added `"alwaysLoad": true` and `"instructions"` to the server config in `notes-mcp.json`, `settings.json`, and `config.toml`. `alwaysLoad` bypasses Tool Search deferral and loads tool schemas at session start.

*Prevention:* Any MCP server providing context or memory tools that Claude should use proactively must set `alwaysLoad: true`. Leave other servers on the default deferred behaviour to conserve the context window.

---

## 2026-07-13 — Topic graph view rendered only the topic node on live topics

*Summary:* The new graph view (`/topics/:id/graph`) worked against test fixtures but showed a single topic node for real topics — every message was skipped.

*Root cause:* The parser classified messages by `msg.type` (`user`/`agent`). That field exists only in topic *export* logs, where `topic_export.py` derives it from the DB `sender` column. Live `GET /messages` rows (`MessageOut`) carry `sender` (`user`/`agent`/`event`) and no `type`. All test fixtures were authored from exported logs, so the suite never exercised the live shape, and the parser's fall-through dropped unmatched messages silently — masking the failure.

*Fix applied:* `transcriptGraph.js` accepts both shapes (`type` first, then `sender`, with `event` mapping to the user side since event rows are dispatched prompts), and unmatched messages now emit an `unknown_event_type` diagnostic instead of vanishing. Regression tests RG-01 cover MessageOut-shaped rows for all three senders plus the unknown-sender diagnostic.

*Prevention:* When a frontend consumes an API response, at least one fixture must mirror the API schema (`MessageOut`), not a derived export format. Never let a classifier fall through silently — every unmatched branch should emit a diagnostic so gaps surface in the UI instead of producing an empty view.

---

## 2026-07-13 — Graph node chevron did nothing: Vue Flow swallows custom-node emits

*Summary:* The per-node expand/collapse chevron in the topic graph view (#248) was completely inert — clicking it neither toggled the subtree nor selected the node.

*Root cause:* Custom node components rendered through Vue Flow's `:node-types` map are mounted internally by the library; events they `$emit` (`expand-toggle`, `select`) are **not** forwarded to the listeners bound on `<VueFlow>`. The only wired path was `@node-click` (a DOM-level handler), and the chevron's `@click.stop` suppressed even that. The same emits worked in `NodeDetailPanel` because that component is instantiated directly by the view, which hid the bug during panel-based testing.

*Fix applied:* `TopicGraph.vue` now injects an `onExpandToggle` callback (plus a `hasChildren` flag) into each node's `data` payload; node components invoke the callback instead of emitting. Chevrons render only when the node actually has children.

*Prevention:* When a component is mounted *by a library* rather than by our own template, do not rely on custom emits reaching our listeners — pass callbacks (or use provide/inject) through the data the library forwards. UAT for interactive canvas elements must click the element inside the canvas, not only its side-panel equivalent.

---

## 2026-08-14 — CI broke on a docs-only PR: unpinned `mcp` resolved to 2.0.0

*Summary:* PR #257 (pure documentation) failed `Build and test` with `ModuleNotFoundError: No module named 'mcp.server.fastmcp'` in `src/notes_mcp/server.py`, blocking merge. Master's last green run was 2026-07-26; every branch run after 2026-07-28 would have failed identically.

*Root cause:* `requirements.txt` pinned `mcp>=1.0.0` with no upper bound. The `mcp` package released 2.0.0 on 2026-07-28, which removed the `mcp.server.fastmcp` module. CI installs fresh on every run, so the first run after the release picked up 2.0.0 and the import broke — the failure surfaced on whatever PR ran next, regardless of its diff.

*Fix applied:* Pinned `mcp>=1.0.0,<2` in `requirements.txt`. Verified locally: pip resolves 1.29.0 and all 10 `tests/notes_mcp/test_server.py` tests pass. Migrating `notes_mcp` to the mcp 2.x API is separate follow-up work, not part of this fix.

*Prevention:* Runtime dependencies need an upper bound on the major version (`<N+1`) — `>=` alone means any upstream major release can break CI for unrelated PRs, and the breakage lands on whoever pushes next, disguised as their failure. When a green branch suddenly fails on code the diff never touched, diff the CI run dates against dependency release dates before debugging the code.

---

## 2026-08-16 — delegate_task 422'd on real agents: token tested at every layer except the one that carries it

*Summary:* Phase-b UAT on v4.20-rc3 found every orchestrate MCP tool call rejected with a missing `dispatch_token` — the architect agent fell back to its built-in subagent tool, silently bypassing orchestration. All 760 tests were green.

*Root cause:* The per-dispatch token chain has four legs: master generates it (dispatch payload) → agent loop injects it into the CLI subprocess env → MCP config passes it to the MCP server process → MCP server sends it back to master. Legs 1 and 4 were implemented and tested; legs 2 and 3 (`mqtt_loop.py` orch-env dict, `config/*-mcp.json` env passthrough) were never written. Endpoint tests fetch tokens straight from the DB, so the whole env transport was untested.

*Fix applied:* `dispatch_token` added to the orch-env dict in `mqtt_loop._process_prompt` and `DISPATCH_TOKEN=$DISPATCH_TOKEN` added to both MCP config commands. Regression test asserts the prompt payload's token reaches the subprocess env. v4.20-rc4.

*Prevention:* When a value must cross process boundaries (payload → env → child process → HTTP), write at least one test per hop, or one test that spans the transport chain — endpoint-level tests that synthesize the value prove nothing about delivery. UAT on a real agent image is the only leg-2/leg-3 coverage we currently have; treat "agent improvised around a tool failure" in a trace as a red flag, not a curiosity.

---

## 2026-10-25 — SQLAlchemy needs `sqlite_autoincrement=True` for SQLite AUTOINCREMENT; reflection and parity checks need sqlite_master

*Summary:* `test_chunks_id_is_autoincrement` failed because the Alembic baseline created `chunks.id` without the SQLite `AUTOINCREMENT` keyword, even though the Column was declared `autoincrement=True`. The legacy DDL uses `INTEGER PRIMARY KEY AUTOINCREMENT`, so the two schemas diverged.

*Root cause:* SQLAlchemy's `autoincrement=True` on a `Column` controls Python-side INSERT behaviour (whether SQLAlchemy attempts to retrieve the generated key) but does **not** affect the emitted DDL. On SQLite, the `AUTOINCREMENT` keyword in `CREATE TABLE` requires a separate table-level option: `sqlite_autoincrement=True` on `op.create_table(...)`. Without it, `INTEGER PRIMARY KEY` is emitted, which SQLite treats as a rowid alias (monotonically increasing but reusing deleted max+1 rowids) — subtly different from strict `AUTOINCREMENT` (never reuses a rowid). Additionally, SQLAlchemy's SQLite reflect layer never populates `autoincrement=True` via `inspect()` even for tables that do carry the keyword, so a parity test that compares inspect() results would silently pass regardless. The only reliable check is to read the raw `CREATE TABLE` DDL from `sqlite_master` and search for the `AUTOINCREMENT` keyword directly.

*Fix applied:* Added `sqlite_autoincrement=True` as a table-level kwarg to `op.create_table("chunks", ...)` in `alembic/versions/000000000001_baseline.py`. With this flag, SQLite emits `INTEGER NOT NULL PRIMARY KEY AUTOINCREMENT`; PostgreSQL emits `SERIAL`; MySQL emits `AUTO_INCREMENT` — all correct for those dialects. Only `chunks` uses `AUTOINCREMENT` in the legacy DDL (confirmed via grep on `_prebaseline.py`); no other tables required changes.

*Prevention:* (1) To emit SQLite `AUTOINCREMENT` via Alembic, always set `sqlite_autoincrement=True` on `op.create_table`, not just `autoincrement=True` on the Column. (2) Never trust `inspect().get_columns()[n]["autoincrement"]` on SQLite — the flag is always `False` regardless of DDL; use `sqlite_master` DDL text instead. (3) Expression-based and partial indexes are also skipped by SQLAlchemy reflection with a `SAWarning`; parity tests for those must also query `sqlite_master` directly, comparing normalised DDL strings rather than inspect() results.

---

## 2026-10-25 — M1 chunk B: engine() resolution order and test isolation

**Summary:** Changing `engine()` to prefer DATABASE_URL over explicit `db_path_or_url` arguments breaks tests that create per-test SQLite DBs by passing explicit paths to `get_connection()`.

**Root cause:** M0 engine() precedence was: DATABASE_URL > explicit arg. In M1, setting a session DATABASE_URL in conftest.py caused all `get_connection(explicit_path)` calls to connect to the session DB instead of the test-specific DB, breaking test isolation.

**Fix applied:** Flipped engine() resolution order so explicit `db_path_or_url` wins over DATABASE_URL. Integration tests that set MASTER_DATA_DIR and pass a plain path continue to use that path. Production code in main.py stores the resolved URL (not a plain path) in `app.state.db_path`, so production is unaffected.

`main.py` was updated to compute the DB URL as `DATABASE_URL or sqlite+pysqlite:///MASTER_DATA_DIR/master_data.db` directly rather than calling `resolve_db_url()`, preserving backward compatibility for tests that only set MASTER_DATA_DIR without DATABASE_URL.

**Prevention:** When switching a default DB URL, audit all call sites that pass explicit db_path arguments to engine()/get_connection(). Explicit paths and session-level env overrides should not silently conflict.

---

## 2026-10-25 — M1 chunk B: _dbapi_graveyard pattern is wrong

**Summary:** Keeping closed DBAPI connection objects alive in a module-level deque to prevent CPython from reusing their memory address is production-unsafe and incorrect. The graveyard was added to make a test pass rather than fixing the test itself.

**Root cause:** Test `test_concurrent_threads_get_distinct_dbapi_connections` used `id()` on DBAPI objects AFTER closing the connections, making the comparison meaningless (CPython may reuse the freed memory). Rather than fixing the test, the original implementation added a graveyard to keep closed objects alive.

**Fix applied:** Removed `_dbapi_graveyard` from production code. Fixed the test by (1) adding a second barrier so both threads hold their connections open simultaneously while recording object references, and (2) comparing object identity (`is not`) rather than `id()` which is only meaningful when both objects are alive.

**Prevention:** Never add production-code workarounds for test inadequacies. Fixing the test's comparison strategy is the correct approach.

---

## 2026-10-25 — M1 infra: Postgres overlay, Compose profiles and shared .env

**Summary:** Design section 9's overlay sketch would have broken managed-DB mode and silently disarmed the SQLite-upgrade safety net; several other traps surfaced while wiring dev, deploy and CI.

**Root cause / findings:**
- Compose interpolates every service, including those in inactive profiles, so `POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?...}` on the `postgres` service fails `config` even when `COMPOSE_PROFILES` is unset. Verified with Compose v5.6.
- Setting `DATABASE_URL` to the bundled URL in the overlay makes it an explicit choice, so master's legacy-SQLite check (design section 11) would never fire. The overlay passes `DATABASE_URL` through verbatim and lets master build the default URL from `POSTGRES_PASSWORD`.
- `tests/conftest.py` checks `"DATABASE_URL" in os.environ`. A passthrough like `DATABASE_URL: ${DATABASE_URL:-}` makes the key exist (empty) in the container and disables the `TEST_DATABASE_URL` and per-test SQLite fallbacks. The passthrough therefore lives in the postgres overlay (not the base), and CI passes `DATABASE_URL` explicitly when that overlay is layered.
- There is one repo-root `.env` (ADR-0016), not `.env.staging`. Dev recipes read the same file, so a staging `DATABASE_URL` or `POSTGRES_PASSWORD` would leak into branch stacks. Dev recipes now export their own values (an exported empty value beats the `.env` file that Compose also reads).
- After migrating SQLite to Postgres the old `master_data.db` stays in the volume, so `DATABASE_URL` must be set explicitly or master refuses to start. `snapshot-and-migrate` also needs the legacy SQLite brought to the current schema first (booting the new image once on SQLite does this).
- The cross-dialect db tests DROP tables on `TEST_POSTGRES_URL`, so CI points it at a second database (`master_xdialect`), not the one used by `TEST_DATABASE_URL`.

**Fix applied:** `.sre/db-env.sh`, `docker-compose.postgres.yml`, `.sre/test-db.sh`, justfile and CI changes (see commits referencing #268); staging cut-over written into `.sre/operations/deploy.md`.

**Prevention:** Validate overlays with `docker compose config` under every profile combination (the `Compose config` CI job does). Never default `DATABASE_URL` in compose. Do not add env passthroughs to the base file without checking `tests/conftest.py` presence semantics.


## 2026-10-25 — CI test image missing Alembic files after M1 startup switch

- **Summary:** After M1 made `startup_db()` run Alembic at app startup, every CI leg (sqlite/postgres/mysql) failed with `alembic.util.exc.CommandError: No 'script_location' key found in configuration` (~290 errors).
- **Root cause:** CI builds its image from `Dockerfile.test`, a separate file from `Dockerfile`. Chunk A added `COPY alembic/ alembic.ini scripts/` only to `Dockerfile` (prod stage). M0 passed CI because its startup did not load Alembic. Local venv runs could not catch it because the repo root always has the files.
- **Fix:** Copy `alembic`, `alembic.ini`, `scripts` in `Dockerfile.test`. Added `tests/test_image_contract.py::test_image_ships_alembic_and_db_tooling`, which runs inside the image and fails if they are missing.
- **Prevention:** When adding a runtime file the app loads from disk, update *both* `Dockerfile` and `Dockerfile.test`, and add a contract test that runs in the image.

## 2026-10-25 — Alembic `fileConfig` silenced app loggers (caplog tests failed)

- **Summary:** After startup began running Alembic, caplog-based tests in `test_notify`, `test_notes`, `test_event_actions` and `test_master_chunks` saw no log records when they ran after any `TestClient(app)` test.
- **Root cause:** `alembic/env.py` called `logging.config.fileConfig(alembic.ini)`, whose default `disable_existing_loggers=True` disables every logger not named in `alembic.ini` for the rest of the process. That affects production logging too, not just tests.
- **Fix:** `fileConfig(..., disable_existing_loggers=False)` in `alembic/env.py`.
- **Prevention:** Never call `fileConfig` without `disable_existing_loggers=False` in code that runs inside the app process.

---

## 2026-10-25 — Unclosed SQLAlchemy connections on Postgres cause indefinite CI hang

**Summary:** CI postgres leg hung for 1h47m (job 40179109315). The last test to log was `test_sqlite_to_postgres_row_counts_match`. Every subsequent test that called `snapshot import --yes` waited indefinitely for ACCESS EXCLUSIVE on tables that were already locked.

**Root cause:** `engine.connect().execute(...)` called in a loop without a context manager. Each iteration opens a DBAPI connection and immediately abandons it — the connection stays in "idle in transaction" state (SQLAlchemy 2 auto-begins). `engine.dispose()` in the `finally` block does not close already-checked-out connections; it only invalidates the pool for future checkouts. The abandoned connections held ACCESS SHARE locks. The next test ran `snapshot import --yes` in a subprocess, which tried to DELETE from those tables and waited forever for ACCESS EXCLUSIVE.

**Fix applied:**
- `tests/master/db/test_m1_snapshot.py`: changed `engine.connect().execute(...)` inside the loop to a single `with engine.connect() as conn:` wrapping the entire loop — one connection, all SELECTs inside it, closed deterministically on exit.
- `src/master/db/snapshot.py`: added `_acquire_truncate_locks()` which sets `SET LOCAL lock_timeout` (Postgres) or `SET SESSION innodb_lock_wait_timeout` (MySQL), then pre-locks all application tables before the DELETE phase. On `LockNotAvailable`/`OperationalError`, prints "target database is in use (lock timeout after …) — stop master before importing; see docs/guides/runbooks/migrate-sqlite-to-postgres.md" and exits non-zero.
- `.sre/test-db.sh`: added `PGOPTIONS=-c lock_timeout=60s` to the postgres RUN_ENV so every libpq/psycopg connection in CI has a 60 s lock ceiling — a background safety net.
- `.github/workflows/ci.yml`: added `timeout-minutes: 25` to the `test` and `test-mysql` jobs so a future hang kills the job rather than burning the 6-hour runner limit.

**Prevention:** Always use `with engine.connect() as conn:` (or `engine.begin()`). Never call `engine.connect()` without a context manager or explicit `.close()`. `engine.dispose()` is not a substitute — it does not close checked-out connections. Test code that runs destructive operations (TRUNCATE, DROP, bulk DELETE) in a subprocess must ensure the in-process connections from the previous step are closed before the subprocess is launched.

---

## 2026-10-25 — M1 code review: `_fix_insert_bool_literals` shim removed as unreachable dead code

**Summary:** Code review of PR #272 (M1, #268) found that `_fix_insert_bool_literals`, `_extract_insert_bool_positions`, and the bool-coercion branch inside `_qmark_to_named` in `src/master/db/__init__.py` were unreachable in production: every INSERT and UPDATE touching boolean columns (`messages.silent`, `staffs.is_default`, `event_actions.enabled/structured_output/silent`) already uses `text()` with named `:param` bindings and explicit Python `bool()` values. The old-style qmark path that called the shim was never exercised. The shim also had a latent bug: multi-row VALUES clauses would fail to rewrite correctly.

**Root cause:** The shim was introduced in commit `4679a32` to handle boolean coercion on Postgres for call sites that had not yet been converted to `text()`. By the time that commit landed, all boolean-column call sites had already been converted. The shim therefore never ran.

**Fix applied:** Deleted `_BOOLEAN_COLS`, `_fix_insert_bool_literals`, `_extract_insert_bool_positions`, and the `coerce_bool_positions` parameter from `_qmark_to_named`. Simplified `_ConnectionShim.execute`'s old-style path accordingly. Added a static analysis guard test (`test_no_bare_bool_literals_in_boolean_columns`) that scans `src/` for INSERT/UPDATE string literals assigning bare `0` or `1` to known boolean columns, so the class of bug cannot reappear silently.

**Prevention:** When adding a compatibility shim, add a test that verifies the shim is actually exercised. When all call sites for a feature are converted, delete the shim immediately rather than leaving it in place. Static analysis guards (AST or regex scans) in the test suite are more reliable than manual code review for catching literal-value mistakes in SQL strings.

**Correction (same day):** The review finding was only partially correct.  `_fix_insert_bool_literals` IS reached by test-fixture code that uses old-style embedded-literal SQL (`VALUES (... 0 ...)`) without bound params.  Postgres Leg CI immediately failed with `DatatypeMismatch: column "silent" is of type boolean but expression is of type integer`.  `_BOOLEAN_COLS` and `_fix_insert_bool_literals` were restored for the old-style (no-params) code path in `_ConnectionShim.execute`.  Only the truly unreachable parts were removed: `_extract_insert_bool_positions` (qmark+bool-column path, never used in production) and the `coerce_bool_positions` branch inside `_qmark_to_named`.  The `test_no_bare_bool_literals_in_boolean_columns` guard allowlists `tests/` so test fixtures are not flagged.  The lessons: run the Postgres leg locally (or watch CI before pushing) when deleting anything that touches the type-coercion path; grep production code is not sufficient.

---

## 2026-10-25 — Runtime boolean SQL rewriter removed; bound bools enforced by guard test

**Summary:** `_fix_insert_bool_literals` and `_BOOLEAN_COLS` were deleted from `src/master/db/__init__.py`. All test fixtures that embedded literal `0`/`1` for boolean columns (`enabled`, `structured_output`, `is_default`, `silent`) were converted to `?` placeholders with Python `True`/`False` bound values. The guard test `test_no_bare_bool_literals_in_boolean_columns` was extended to scan both `src/` and `tests/` with no allowlist for test fixtures, and now also checks INSERT VALUES positional slots in addition to UPDATE SET and WHERE comparisons.

**Root cause:** The rewriter contained a confirmed bug: only the first row of a multi-row `VALUES (row1), (row2)` clause was rewritten. It was kept in production code solely to support test fixtures that embedded bare integer literals — an inversion of the correct dependency direction. Production code should not carry a correctness shim for test code.

**Fix applied:** Converted all 12 test-fixture INSERT sites across `tests/master/test_event_actions.py`, `tests/master/test_timezone_audit.py`, and `tests/master/test_db.py` to bind `True`/`False` as `?` parameters. Deleted `_BOOLEAN_COLS`, `_fix_insert_bool_literals`, and the dialect-conditional call site in `_ConnectionProxy.execute`. Updated `_find_bare_bool_literals_in_sql` in the guard test to accept a list of roots, removed `tests/` from the allowlist, and added `_check_insert_values_positions` to catch positional literal violations in INSERT VALUES clauses.

**Prevention:** SQL boolean columns must always receive Python `bool` values through bound parameters — never embedded integer literals in SQL text. The guard test now enforces this across the entire codebase (src and tests) with no escape hatches except the SQLite-only migration file `_prebaseline.py`.

## 2026-10-24 — Agent-container state under `/workspace` is not persistent

*Summary:* The mr-deed design put session trajectories at `/workspace/sessions/mr-deed/`, assuming `/workspace/sessions/` was a volume. Writing the docs exposed that it isn't: sessions would have been lost on every agent re-spawn.

*Root cause:* `agent_runner.spawn_agent` force-removes and recreates the agent container on every spawn, and only `~/.claude` and `~/.codex` are named volumes. `/workspace` (repo clone, worktrees, `/workspace/sessions/`) lives in the container's writable layer. Claude's workspace/global session cwd under `/workspace/sessions/` only works because Claude stores the actual session data in `~/.claude`.

*Fix applied:* A per-workspace named volume `codex-mrdeed-{workspace_id}` is mounted at `/home/appuser/.mr-deed`, and sessions are stored at `/home/appuser/.mr-deed/sessions/`. Both agent images pre-create the directory as `appuser`, because Docker initialises a new named volume from the image path's ownership; without it the volume would be root-owned. An unwritable session directory produces a named error reply.

*Prevention:* Anything an adapter must keep across turns or restarts needs an explicit named volume in `spawn_agent`, plus a mount point pre-created as `appuser` in every agent image. Never assume a path under `/workspace` persists.

---

## 2026-11-03 — Every mr-deed model call failed: litellm 1.103+ needs mcp 2.x, we pin mcp<2

*Summary:* Dev-env UAT for the mr-deed adapter found that every real model turn failed with `ImportError: cannot import name 'CacheableResult' from 'mcp.types'`. The failure only came after about 128s of retries, and the reply was `(mr-deed crashed: ImportError)`. All unit tests were green.

*Root cause:* mr-deed depends on litellm without an upper bound, and pip resolved litellm 1.106.6. Since 1.103.0, litellm's tool-call path imports its MCP client, which needs `mcp>=2.2` (declared only under litellm's optional `mcp`/`proxy` extras). codex-slack installs `mcp<2` for `notes_mcp` (`mcp.server.fastmcp` was removed in 2.0), so litellm found an `mcp` that was too old. mr-deed sends the `bash` tool on every call, so every call broke. Unit tests use mr-deed's deterministic model and never reached litellm. mr-deed's retry loop doesn't treat `ImportError` as fatal, hence the long delay.

*Fix applied:* Pinned `litellm>=1.75.5,<1.103` in `requirements.txt`, with a comment. 1.102.4 declares `mcp<2` for its extras and completes tool calls with mcp 1.30. Added `test_litellm_tool_calls_work_with_installed_mcp`, which makes a tool call through litellm offline (`mock_response`) and fails on 1.103+ in this environment.

*Prevention:* A library that only runs behind a real provider call needs at least one offline test that drives its real call path (`mock_response` for litellm), not just deterministic test doubles. When two pins can meet in a transitive dependency's optional extras, check that dependency's `requires_dist` across versions before leaving it unbounded. Lift the litellm pin together with the `notes_mcp` migration to mcp 2.x.

---

## 2026-11-03 — Recipe tests passed locally, failed in CI: no `.git` or `docs/` in the test image

*Summary:* The new `just migrate` behaviour tests (running the real recipe against a stub `docker`) passed in a git checkout but failed in CI with `fatal: not a git repository` (exit 128), and a doc assertion failed with `FileNotFoundError: docs/releases/v5.1.md`.

*Root cause:* CI runs the suite inside the `Dockerfile.test` image at `/opt/codex-slack`, which copies only selected paths (src, tests, config, alembic, scripts, `.sre`, justfile, compose files) and has no `.git`. The recipe derived `PROJECT_ROOT` from `git rev-parse --show-toplevel`, and the test read files under `docs/`.

*Fix applied:* `migrate` uses `{{ justfile_directory() }}` for `PROJECT_ROOT`. The doc assertions check `.sre` runbooks unconditionally and `docs/` files only when present. Verified by running `tests/deploy_contract` in a temp tree with exactly the image's copied paths.

*Prevention:* Tests that execute repo tooling must not assume a git checkout or paths outside `Dockerfile.test`'s `COPY` list. Before pushing, run new tooling tests in a copy of the image's file set (or `just test`), not only in the worktree.

---

## 2026-11-04 — Snapshot export OOM-killed on staging: psycopg buffers the whole result set

*Summary:* `just migrate staging v5.1-rc2` died with exit 137 during `scripts/db.sh snapshot-and-migrate`, before any migration ran. Master was left stopped, and the database was unchanged (still at `000000000001`).

*Root cause:* `export_snapshot` read each table with `conn.execute(text('SELECT * FROM t'))` and then `fetchmany(500)`. With psycopg 3 that's a client-side cursor, so `execute()` pulls the entire result set into the process; `fetchmany` only slices it. The one-off migrate container inherits the master service's `memory: 1g` limit, and the large `messages`/`chunks` tables (transcripts) exceeded it. The JSONL writing streamed; the DB read didn't. Tests never noticed because fixture tables are tiny.

*Fix applied:* Export reads through `_stream_table()`, which uses `execution_options(stream_results=True, max_row_buffer=500)` and so a psycopg server-side cursor. A regression test asserts a `ServerCursor` on the Postgres CI leg.

*Prevention:* For anything that reads whole tables on Postgres (exports, backfills, reports), use `stream_results=True` or `yield_per`. A batched `fetchmany` loop alone does not bound memory. Size checks for tooling should assume production-sized tables, not fixtures.

---

## 2026-12-14 — `MASTER_AGENT_MEM_LIMIT` silently ignored by `just deploy` / `just dev-up`

**Summary:** The v4.15-rc8 agent memory limit was configurable via `MASTER_AGENT_MEM_LIMIT`, and the docs told operators to set it in the master container's env. But `docker-compose.yml` never listed the variable in master's `environment:` block, and no `env_file:` is used. Setting it in the shell or `.env` before `just deploy` had no effect: master always saw it unset and fell back to `1g`. Setting it to `2g` didn't raise the cap, and setting it to empty didn't disable it.

**Root cause:** The rc8 change added the setting in `src/master/config.py` and unit tests for config parsing and spawn kwargs. Nothing tested the last step, from the host env through compose into the master container. Compose only interpolates variables that the compose file explicitly references, so new master settings are dropped unless they are also added to `docker-compose.yml`.

**Fix applied:** Added `MASTER_AGENT_MEM_LIMIT: ${MASTER_AGENT_MEM_LIMIT-1g}` to master's `environment:` in `docker-compose.yml`. It uses the non-colon form because `${VAR:-1g}` would rewrite an explicit empty value to `1g` and break the documented "empty disables" behaviour. Added contract test SC-33 (`test_base_master_forwards_agent_mem_limit`) and documented the variable in `docs/references/config.md` and `.env.example`.

**Operational note:** A new value only applies to agent containers created after master restarts. At startup, master skips agents that are already running (`respawn_skip reason=already_running`), and idle-stopped agents are restarted as the same container. Both keep the limit they were created with. Restart the agent (or recreate the workspace) to apply a new limit.

**Prevention:** Any new master env setting meant to be operator-tunable must be added to (1) `src/master/config.py`, (2) master's `environment:` in `docker-compose.yml`, (3) `docs/references/config.md`, and (4) `.env.example`. A unit test on config parsing alone does not prove the setting is reachable in a deploy.

---

## 2026-12-15 — mr-deed reply showed "(no output)" when a local model submitted a bare sentinel

*Summary:* On v5.1-rc4, a mr-deed staff backed by an Ollama model answered a question correctly in its trace, but the chat reply was `(no output)`. The answer was only visible inside the folded step trace.

*Root cause:* mr-deed's submission protocol takes the reply from the submit command's stdout — everything after the `COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` line. Weaker (typically local) models write the answer as assistant message text and then run a bare `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`, so the submission is empty and the runner surfaced `(no output)`. Compounding it, both shipped configs' `format_error_template` explicitly told the model to end with the bare sentinel "without any other command".

*Fix applied:* Fixed upstream at the layer that owns the protocol (mr-deed issue #15 → PR #16): mr-deed ≥ 0.2.0 defaults `empty_submission: nudge`, returning a corrective observation instead of ending the run, so the model resubmits with the reply embedded. codex-slack bumped the pin to v0.2.1 (which also sets `LITELLM_MODE` at import, matching our existing workaround) and corrected the misleading bare-sentinel guidance in `config/mr-deed/default.yaml` and `ollama.yaml`. A downstream salvage patch in `_exit_reply` (PR #285) was deliberately rolled back in favour of the upstream fix. Regression tests cover the nudge-then-resubmit path and step-limit termination when a model never complies.

*Prevention:* When a bug's root cause is an upstream dependency's protocol, fix it upstream and bump the pin — don't paper over it downstream. Keep every prompt template consistent with the protocol it belongs to: the format-error guidance taught exactly the mistake the protocol couldn't tolerate. Exercise mr-deed configs against at least one small local model during UAT; protocol-compliance failures don't show up with models that follow instructions well.

---

## 2026-12-29 — Host ssh-agent keys lost on master restart; stale inode + session-scoped agent (#288, PR #289)

*Summary:* After a host ssh-agent restart (logout, reboot, or manual `ssh-agent -s`), the master container's bind-mounted socket went stale: the host socket file at the same path had a new inode, but the container's mount still pointed at the dead one. Because the host ssh-agent is session-scoped, it also died on logout with no mechanism to reload keys on headless Docker hosts (`DEV_DOCKER_HOST`, `STAGING_DOCKER_HOST`). Agents failed `stage_preflight` with an SSH agent socket error and fell back to `GH_TOKEN` (or errored if no token was set). The documented workaround (`export MASTER_SSH_AUTH_SOCK_PATH="$SSH_AUTH_SOCK" && docker compose restart master`) is manual, racy, and impossible on headless remote hosts.

*Root cause:* Two independent failure modes:
1. **Bind-mounting a socket file pins the inode.** The container holds a file descriptor to the original inode. When the host agent restarts, the new socket is a new inode at the same path; the container's mount never sees it.
2. **The host ssh-agent is session-scoped.** On headless remote hosts there is no login session to restart the agent and re-run `ssh-add` after a reboot.

*Fix applied:* Introduced an `ssh-agent` sidecar service (PR #289). The sidecar runs `ssh-agent -a /run/ssh-agent/agent.sock` from a passphrase-less key directory (`MASTER_SSH_KEY_DIR`) bind-mounted read-only. The socket lives on a named Docker volume (`ssh_agent_sock`) mounted as a *directory* (`/run/ssh-agent/`) into master and all spawned agent containers. Directory mounts do not pin the socket inode; a sidecar restart recreates the socket inside the stable directory mount. The sidecar carries `restart: unless-stopped` and re-loads keys on every restart, so host reboots are fully automated. Enabled via `COMPOSE_PROFILES=ssh-agent` + `docker-compose.ssh-agent.yml`. The legacy `MASTER_SSH_AUTH_SOCK_PATH` path is deprecated and scheduled for removal one minor release after merge.

*Prevention:* Never bind-mount a socket file into a long-lived container (`/run/ssh-agent.sock:/run/ssh-agent.sock`). Mount the containing directory instead (e.g. a named volume at `/run/ssh-agent/`), or own the socket in-stack with a sidecar. A socket file bind-mount pins the inode and silently goes stale on any peer restart. The directory mount is immune because the directory inode is stable even when the socket file inside is recreated.

---

## 2026-12-29 — deploy_contract tests pass locally but fail in CI: new repo-root files missing from the test image (#288 follow-up)

*Summary:* The new `tests/deploy_contract/test_ssh_agent_contracts.py` passed in the repo checkout but failed in the CI "Build and test" jobs with `FileNotFoundError: /opt/codex-slack/docker-compose.ssh-agent.yml`.

*Root cause:* CI runs pytest inside an image built from `Dockerfile.test`, which copies an explicit allowlist of repo-root files. New compose overlays referenced by contract tests were not added to that COPY list, so they did not exist inside the image.

*Fix applied:* Added `docker-compose.ssh-agent.yml` and `docker-compose.ssh-agent-legacy.yml` to the COPY lists in `Dockerfile.test` and `Dockerfile`.

*Prevention:* When adding a repo-root file that a `tests/deploy_contract/` test reads, also add it to the `Dockerfile.test` COPY allowlist (and `Dockerfile` if the prod/test stage needs it). Local pytest cannot catch this; only the containerized run does.

---

## 2026-12-31 — ssh-agent sidecar crash-looped on first real deploy: root-owned named volume (#288 follow-up)

*Summary:* First real deploy with the `ssh-agent` profile failed: `Container codex-slack-ssh-agent-1 ... optional dependency "ssh-agent" failed to start`, master started without SSH. All unit and contract tests were green; only a real `docker compose up` exposed it.

*Root cause:* `/run/ssh-agent` did not exist in the image. When Docker mounts a fresh named volume at a path absent from the image, it creates the mountpoint root-owned. The sidecar runs as `appuser` (uid 1000) and `ssh-agent -a` could not bind its socket in a root-owned directory, so the entrypoint exited and the container crash-looped until compose gave up on the dependency.

*Fix applied:* `RUN install -d -o appuser -g appuser /run/ssh-agent` in the Dockerfile prod stage — a fresh volume now inherits appuser ownership from the image mountpoint (same pattern as `/home/appuser/.mr-deed/sessions`). The sidecar script also fails fast with a remediation message (`docker volume rm <name>`) when the socket dir is not writable, which covers volumes created by pre-fix images. Contract test TC-37 pins the Dockerfile directive.

*Prevention:* Every named volume mounted by a non-root service must have its mountpoint pre-created in the image with the right ownership. Unit tests cannot catch this class of bug — it only appears when a real daemon materializes the volume — so any new named volume needs a real `up` on a clean host (no pre-existing volumes) before the change ships.

---

## 2027-01-01 — Stale SSH_AUTH_SOCK survived container recreation: env frozen in resumed agent sessions (#288 follow-up)

*Summary:* After upgrading staging to the ssh-agent sidecar, an existing workspace's agent still used `SSH_AUTH_SOCK=/run/ssh-agent.sock` even after its container was removed and recreated with the correct env. New workspaces were fine. Inside the container, PID 1 and `docker exec` shells showed the correct value; only the resumed session's shell tool saw the old one.

*Root cause:* Two layers of frozen environment. (1) Container env is fixed at creation and master skips respawn for existing agents — recreating the container fixes that layer. (2) The agent CLI's resumed session restores shell state captured when the session first started; that state lives in the persistent per-workspace volume (`codex-claude-<ws>`), so it survives container recreation and keeps serving the pre-upgrade `SSH_AUTH_SOCK` to the session's shell tool.

*Fix applied:* No code change — both behaviors are by design (session continuity). Documented in the runbook's migration notes: recreate agent containers after an env-contract change, and start fresh sessions for workspaces whose resumed sessions predate it; stale sessions can pass `SSH_AUTH_SOCK=/run/ssh-agent/agent.sock` explicitly per command until rotated.

*Prevention:* When a change alters env vars that agents consume (paths, sockets, endpoints), the rollout checklist must cover all three layers: master env (compose), agent container env (recreate containers), and resumed session state (new sessions). Checking only `docker exec` env gives a false all-clear — the session's tool shell can disagree with the container.
