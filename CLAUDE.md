# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

Factory Inventory Management System Demo with GitHub integration - Full-stack application with Vue 3 frontend, Python FastAPI backend, and in-memory mock data (no database).

> ⚠️ **This repository and any fork you create are PUBLIC.** Do not commit credentials, internal hostnames, or private registry URLs. `client/.npmrc` pins the public npm registry and `client/package-lock.json` is gitignored to prevent locally-configured registries from leaking into commits — leave both in place.

## Critical Tool Usage Rules

### Subagents
Use the Task tool with these specialized subagents for appropriate tasks:

- **vue-expert**: Use for Vue 3 frontend features, UI components, styling, and client-side functionality
  - Examples: Creating components, fixing reactivity issues, performance optimization, complex state management
  - **MANDATORY RULE: ANY time you need to create or significantly modify a .vue file, you MUST delegate to vue-expert**
- **code-reviewer**: Use after writing significant code to review quality and best practices
- **Explore**: Use for understanding codebase structure, searching for patterns, or answering questions about how components work
- **general-purpose**: Use for complex multi-step tasks or when other agents don't fit

### Skills
- **backend-api-test** skill: Use when writing or modifying tests in `tests/backend` directory with pytest and FastAPI TestClient

### MCP Tools
- **ALWAYS use GitHub MCP tools** (`mcp__github__*`) for ALL GitHub operations
  - Exception: Local branches only - use `git checkout -b` instead of `mcp__github__create_branch`
- **ALWAYS use Playwright MCP tools** (`mcp__playwright__*`) for browser testing
  - Test against: `http://localhost:3000` (frontend), `http://localhost:8001` (API)

## Stack
- **Frontend**: Vue 3 + Composition API + Vite (port 3000)
- **Backend**: Python FastAPI (port 8001)
- **Data**: JSON files in `server/data/` loaded via `server/mock_data.py`

## Quick Start

```bash
# Backend
cd server
uv run python main.py

# Frontend
cd client
npm install && npm run dev
```

Or start/stop both servers with `./scripts/start.sh` / `./scripts/stop.sh` (also the `/start` and `/stop` skills). API docs: http://localhost:8001/docs

## Commands

```bash
# Backend tests (run from tests/, NOT server/; pytest.ini lives in tests/)
cd tests && uv run pytest -v
uv run pytest backend/test_inventory.py -v                      # one file
uv run pytest backend/test_inventory.py::TestInventoryEndpoints  # one class
uv run pytest -k "test_name"                                    # by name

# Frontend production build (output: client/dist/)
cd client && npm run build
```

- There are no frontend tests and no linter configured (`client/package.json` only has `dev`, `build`, `preview`).
- Backend deps are managed by `uv` (`server/pyproject.toml`, Python >=3.11). `tests/backend/conftest.py` puts `server/` on `sys.path` and imports `main.app`, so tests need the server's dependencies.

## Architecture

- **Backend** (`server/main.py`, ~300 lines): a single-file FastAPI app holding the Pydantic models, the shared filter helpers (`apply_filters`, `filter_by_month`, `QUARTER_MAP`) and every route. `server/mock_data.py` loads `server/data/*.json` once at import time into module-level lists/dicts; nothing persists and edits are lost on restart. `server/generate_data.py` regenerates the sample data. `server/CLAUDE.md` has more backend conventions.
- **Filter semantics**: the value `all` means "no filter" on every query param. `month` accepts `YYYY-MM` or quarters like `Q1-2025`, and matches against each record's `order_date`, which is why inventory has no month filter.
- **Frontend** (`client/src`): `api.js` is the only place that talks to the backend. The base URL `http://localhost:8001/api` is hardcoded there, and it drops params whose value is `all`.
- **Shared state is composable singletons**: `composables/useFilters.js` keeps the four filter refs at module scope, so every view shares one filter state, and `getCurrentFilters()` maps the period to the API's `month` param. `composables/useI18n.js` provides `t('dotted.key')` with an English fallback, locale persisted in `localStorage`, and currency derived from locale (en -> USD, ja -> JPY, see `utils/currency.js`). New UI strings must be added to both `locales/en.js` and `locales/ja.js`.
- **Routing/views**: one view per page in `views/` (Dashboard, Inventory, Orders, Demand, Backlog, Spending, Reports); detail modals live in `components/`.

## Key Patterns

**Filter System**: 4 filters (Time Period, Warehouse, Category, Order Status) apply to all data via query params
**Data Flow**: Vue filters → `client/src/api.js` → FastAPI → In-memory filtering → Pydantic validation → Computed properties
**Reactivity**: Raw data in refs (`allOrders`, `inventoryItems`), derived data in computed properties

## API Endpoints
- `GET /api/inventory` - Filters: warehouse, category
- `GET /api/orders` - Filters: warehouse, category, status, month
- `GET /api/dashboard/summary` - All filters
- `GET /api/demand`, `/api/backlog` - No filters
- `GET /api/spending/*` - Summary, monthly, categories, transactions

## Common Issues
1. Use unique keys in v-for (not `index`) - use `sku`, `month`, etc.
2. Validate dates before `.getMonth()` calls
3. Update Pydantic models when changing JSON data structure
4. Inventory filters don't support month (no time dimension)
5. Revenue goals: $800K/month single, $9.6M YTD all months

## File Locations
- Views: `client/src/views/*.vue`
- API Client: `client/src/api.js`
- Backend: `server/main.py`, `server/mock_data.py`
- Data: `server/data/*.json`
- Styles: `client/src/App.vue`

## Design System
- Colors: Slate/gray (#0f172a, #64748b, #e2e8f0)
- Status: green/blue/yellow/red
- Charts: Custom SVG, CSS Grid for layouts
- No emojis in UI

## Code Conventions
- Always document non-obvious logic changes with comments
