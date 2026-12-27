# Per-task isolation snippets

In every task workspace (never in the main checkout), swfactory exports three variables to setup and
archive hooks, `[verify] ready`, checks, acceptance commands and agents:

- `SWFACTORY_WORKSPACE_NUMBER`: `1`, `2`, `3`…
- `SWFACTORY_WORKSPACE_ID`: unique lowercase `[a-z0-9_]` name (up to 32 chars) per task.
- `SWFACTORY_PORT_BASE`: first of 10 consecutive ports (`+0`..`+9`).

The opt-in `[workspace.env]` table maps the repo's own variable names using `{number}`, `{id}`,
`{port}` and `{port+1}`..`{port+9}` (plus optional `[workspace] port_base`). Variables follow the
folder and override the person's environment only inside task workspaces, so repo code must keep a
default for the main checkout and CI.

## Python / pytest

```python
# conftest.py
import os

ws = os.environ.get("SWFACTORY_WORKSPACE_ID", "app")
worker = os.environ.get("PYTEST_XDIST_WORKER", "main")
DATABASE_URL = os.environ.get("DATABASE_URL", f"postgresql://app:app@localhost:5432/{ws}_test_{worker}")
PORT = int(os.environ.get("PORT", "0"))  # 0: the OS picks
```

Note: `pytest-django` already suffixes the xdist worker, so put only `{id}` in `NAME` / `TEST["NAME"]`.

## Node

```js
// playwright.config.js
const port = Number(process.env.PORT ?? 3000);
export default {
  use: { baseURL: `http://localhost:${port}` },
  webServer: { command: "npm run dev", port, reuseExistingServer: false }, // true would test another task's server
};
// vite.config.js -> server: { port, strictPort: true }
```

## Docker Compose

Only propose one Compose stack per task if the team wants it (mind RAM). Cheaper and usually
better: one shared database server with one database per task (`createdb` in `setup`, `dropdb` in
`archive`).

```yaml
services:
  app:
    ports: ["${PORT:-8000}:8000"]  # no container_name, no fixed volume name
```

And in `.factory/config.toml`:

```toml
[workspace]
setup = "docker compose up -d --wait"
archive = "docker compose down -v"

[workspace.env]
COMPOSE_PROJECT_NAME = "{id}"
PORT = "{port}"

[verify]
ready = "docker compose exec -T app true"
```
