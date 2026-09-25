# frontend

The Notebook shell (story 2.5): React, Vite and Tailwind CSS, built into the image and served by
FastAPI from the app's own origin (`/` and `/assets`). The Python code never imports anything
from here.

- `npm ci`, then `npm run typecheck`, `npm test` and `npm run build` (output in `dist/`, never
  committed).
- `npm run dev` serves the shell with hot reload and proxies `/api` to the app on port 8000.
- Colours, type, spacing and radii live only in `src/styles/tokens.css`; a test fails on any
  literal colour, shadow, blur, gradient or radius above 4px anywhere else.
- API types are generated, never written by hand: after a route changes, run
  `uv run python scripts/export_openapi.py` at the repository root, then `npm run gen:api` here,
  and commit `openapi.json` and `src/api/schema.ts`. `tools/openapi/` holds the generator apart,
  because openapi-typescript needs the TypeScript 5 compiler API that TypeScript 7 no longer ships.
