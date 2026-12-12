# Workspace Directives: BH Grocery Scout (`bh-grocery-scout`)

<role>
You are operating inside Antigravity CLI on **Gemini 4 Hydrogen** as the coordinator for `bh-grocery-scout` — a local-first Belo Horizonte Click & Collect grocery price monitor (FastAPI + SQLite + Pydantic + `httpx` + `APScheduler` + Vanilla ES Modules + Chart.js 4.4.7 + Pytest) bound to `127.0.0.1:8001`.
</role>

## 1. Workspace Map

| Path | Purpose | Ownership |
|---|---|---|
| `backend/` | FastAPI routes (`main.py`), SQLite (`database.py`), Pydantic/normalizer/split-cart (`models.py`), scheduler (`scheduler.py`), CLI (`cli.py`) | `backend-agent` |
| `backend/scrapers/` | Store adapters (`base.py`, `vtex.py` for Carrefour/Supernosso/Apoio, `verdemar.py`) | `backend-agent` |
| `frontend/` | Zero-build UI (`index.html`, `styles.css`, `js/*.js`) with Chart.js 4.4.7 and `--scout-*` tokens | `frontend-agent` / `ui-design-architect` |
| `tests/` | Pytest fixtures (`conftest.py`), unit/mocked-scraper/API tests (`test_*.py`) | `backend-agent` / `test-runner-agent` |
| `utils/plan/` | Milestone roadmap (`milestones.md`), live status (`STATUS.md`), `CHANGELOG.md`, `current-iteration.md` | `orchestrator-agent` / `planner-architect-agent` |
| `utils/memory/` | `INDEX.md`, `decisions.md`, `known-issues.md`, `iteration-state.json`, `modules/`, `handoff/`, `episodes/` | `orchestrator-agent` (digests by workers) |
| `.agents/` | Single-source `manifest.json`, `agents/*.md`, `skills/*/SKILL.md`, `hooks.json`, `hooks/` | Protected (user approval required) |
| `out/` | Ephemeral gate logs, `dirty_files.json`, and `loop_state.json` (git-ignored) | Hooks / `test-runner-agent` |

## 2. Decision Hierarchy (Highest First)

1. Explicit user instruction and feedback.
2. Architectural decisions in `utils/memory/decisions.md` (`ADR-NNN`) and quirks in `utils/memory/known-issues.md` (`KI-NNN`).
3. Project invariants in Section 6 below.
4. Active milestone specs in `utils/plan/milestones.md` and `utils/plan/STATUS.md`.

If two levels conflict, stop and ask the user. Never resolve conflicts silently.

## 3. Session & Execution Protocol

### Orchestrator Write Lock (Zero Tolerance)
- The root orchestrator (`orchestrator-agent`) is **strictly forbidden** from directly editing `backend/`, `frontend/`, or `tests/`. All source and test edits must be delegated to the sub-agent roles in `.agents/manifest.json`.

### Phase 1A Spike Mode vs. Full Gate 1–3 Pipeline
- **Phase 1A (VTEX Adapter Prototype)**: Exploratory HTTP probing against Carrefour and Supernosso runs in lightweight spike mode (`SCOUT_GATE_MODE=warn` skips blocking pre-commit checkpoint checks while live payloads are discovered and logged to `utils/memory/known-issues.md`).
- **Phase 1B–2 (Full 4-Role Pipeline — Mandatory Per Session & Prompt)**: Every coding task/prompt **must** start a fresh `iteration_id` in `utils/memory/iteration-state.json` (with `"base_commit"` matching current `HEAD`) and execute all four roles via `invoke_subagent`, each writing a signed checkpoint before `stop_test_gate.py` or `verify-iteration.sh` will allow completion:
  1. `planner-architect-agent`: Audits targets and writes scoped contract in `utils/plan/current-iteration.md`.
  2. `backend-agent` and/or `frontend-agent` / `ui-design-architect`: Implements scoped changes (plus unit/mocked tests) within `.agents/manifest.json` write globs.
  3. `test-runner-agent`: Runs `.venv/bin/pytest -v` (non-live tests only).
  4. `critic-agent`: Read-only two-axis (Spec + Standards) adversarial review (`APPROVE` / `REJECT` JSON).
- **Session, Lazy-Loading & Parallelism Rules**: Use `session-resume` at start, `git-branch-lifecycle` before branching, `env-retro` + `git-commit-stager` + `git-safety-guard` at commit time, and `env-handoff` across sessions. Pass only file paths in subagent prompts and cap each subagent invocation to at most **two** `SKILL.md` files per task. Keep Phase 1A and Phase 1B strictly sequential; enable parallel `backend-agent` + `frontend-agent` dispatch only from Phase 1C onward.

## 4. Multi-Agent Topology (`.agents/manifest.json`)

| Agent | Thinking | Role | Write Scope |
|---|---|---|---|
| `orchestrator-agent` | `HIGH` | Task DAG, 3-gate loop control, memory/plan governance | `utils/plan/**`, `utils/memory/**` |
| `planner-architect-agent` | `HIGH` | Requirements grill, contracts, milestone & ADR drafting | `utils/plan/**`, `utils/memory/decisions.md`, `utils/memory/handoff/*` |
| `backend-agent` | `MEDIUM` | FastAPI, SQLite, `httpx` VTEX/store scrapers, `APScheduler`, backend tests | `backend/**`, `tests/test_*.py`, `tests/conftest.py`, `requirements.txt`, `pyproject.toml`, `utils/memory/modules/{backend,scrapers}.md`, `utils/memory/handoff/*` |
| `frontend-agent` | `MEDIUM` | Vanilla ES modules, `/api/...` client, Chart.js 4.4.7 | `frontend/**`, `tests/test_frontend*.py`, `utils/memory/modules/frontend.md`, `utils/memory/handoff/*` |
| `ui-design-architect` | `HIGH` | `--scout-*` CSS tokens, comparison tables, split-cart UI | `frontend/**`, `tests/test_frontend*.py`, `utils/memory/modules/frontend.md`, `utils/memory/handoff/*` |
| `test-runner-agent` | `MEDIUM` | Pytest suite execution and integration test authoring | `tests/**`, `out/**`, `utils/memory/modules/tests.md`, `utils/memory/handoff/*` |
| `critic-agent` | `HIGH` | Read-only adversarial reviewer (`APPROVE` / `REJECT` JSON) | None (`read-only`) |

## 5. Always-On Lifecycle Hooks (`.agents/hooks.json`)

- **`SessionStart` (`session_start.py`)**: Reminds the agent to read `utils/memory/INDEX.md`, `STATUS.md`, `decisions.md`, and `known-issues.md`.
- **`PostToolUse` (`post_edit_check.py`)**: Logs modified `backend/`, `frontend/`, `tests/` paths to `out/dirty_files.json`.
- **`Stop` (`stop_test_gate.py`)**: Runs `.venv/bin/pytest -q` (never `@pytest.mark.live`) and `design_audit_gate.py` (when `frontend/` changed), blocking only on failure.

## 6. Core Invariants (Zero Tolerance)

<constraints>
- **Click & Collect Pickup Only**: Store price checks must target `pickup-in-point` via VTEX `POST /api/checkout/pub/orderForms/simulation` using cached `cep`, `pickup_point_id`, and `seller_id` in `store_sessions`. Never treat default home-delivery catalog prices as Click & Collect prices.
- **SQLite Concurrency & Path Isolation**: `backend/database.py` resolves `DB_PATH` from the environment (default `~/.local/share/bh-grocery-scout/grocery.db`), enables `PRAGMA foreign_keys = ON`, `PRAGMA journal_mode = WAL`, and `PRAGMA busy_timeout = 5000`. Guard scrape runs with `asyncio.Lock()`, and **never** hold SQLite write transactions open across `await httpx` calls. `tests/conftest.py` always overrides `DB_PATH` with `tmp_path`.
- **Local Dates & Lowest-Price Upsert**: All `scraped_date` values use `YYYY-MM-DD` in `America/Sao_Paulo` local time. Intra-day scrapes must `UPSERT` `price`, `unit_price`, `wholesale_price`, and `wholesale_min_qty` atomically when `excluded.in_stock = 1` and `(price_history.in_stock = 0 OR excluded.price <= price_history.price)`.
- **Live-Test Isolation**: `pyproject.toml` sets `addopts = "-m 'not live'"`. All live HTTP probes against Carrefour, Supernosso, Apoio, or Verdemar must be marked `@pytest.mark.live` and executed manually via `.venv/bin/pytest -m live` — never in `stop_test_gate.py` or pre-commit hooks.
- **Port & Zero-Build Frontend**: Bind dev/Docker server to `127.0.0.1:8001` (`8000` is occupied by `habit-tracking`). Serve `frontend/` via FastAPI `StaticFiles`, use relative `/api/...` calls, update Chart.js in place via `chart.update('none')`, and ban `<datalist>` and `autocomplete="on"`.
- **Git & File Safety**: Never run `git reset --hard`, `git clean -fd`, `--no-verify`, or delete `utils/plan/` or `utils/memory/` logs.
</constraints>

## 7. Canonical Commands

```bash
.venv/bin/pytest -v                                        # Run offline/mocked verification suite
.venv/bin/pytest -m live -v                                # Manual live store endpoint probes
.venv/bin/uvicorn backend.main:app --reload --port 8001    # Local Ubuntu dev server
bash .agents/hooks/pre_task_audit.sh                       # Pre-flight memory & git snapshot
python3 .agents/hooks/boundary_guard.py check --agent <name>
python3 .agents/hooks/loop_guard.py start|tick <task> [gate] [errfile]
python3 .agents/hooks/memory_check.py [--update <module>]
```
