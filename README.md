# ResolveAI

ResolveAI is a conversational GitHub workspace in development. Register and sign in, connect GitHub, create a project from an accessible repository, browse its issues, and index Python code for hybrid search through the API.

## Local setup

Use Git, Docker with Compose v2, `uv`, Python 3.12, and Node.js 22 LTS or newer with npm. Only PostgreSQL runs in Docker; run FastAPI and Next.js locally.

1. From the repository root, copy the example environment files. Keep the copies local.

   ```sh
   cp .env.example .env
   cp backend/.env.example backend/.env
   ```

   Set `POSTGRES_PASSWORD` in the root `.env` to a generated local password (`openssl rand -hex 24`). Put the same password in `DATABASE_URL` in `backend/.env`. Set `JWT_SECRET` separately with `openssl rand -hex 32`. The default access-token lifetime is 30 minutes (`ACCESS_TOKEN_MINUTES`, range 1–1440).

2. Start PostgreSQL, apply the Alembic migration, and run the API.

   ```sh
   docker compose up -d --wait postgres
   cd backend
   uv sync --locked
   uv run alembic upgrade head
   uv run uvicorn app.main:create_app --factory --reload
   ```

   The API listens at `http://127.0.0.1:8000`. `GET /health` checks that the application is running; it does not query PostgreSQL.

3. In a second terminal, from the repository root, start the frontend.

   ```sh
   cd frontend
   npm ci
   npm run dev
   ```

   Open `http://localhost:3000`. If you use a different API URL, set `NEXT_PUBLIC_API_URL` in `frontend/.env.local` (see `frontend/.env.example`). If you change the frontend URL, set `FRONTEND_ORIGIN` in the backend to match it exactly.

## Authentication

Sign up with a name, email, and password, then sign in. The frontend displays the name and email from `/auth/me`. Passwords are stored only as Argon2id hashes, and the token is never saved in cookies or browser storage.

Signing out or reloading clears the frontend session. Sign-out does not revoke an issued JWT before its expiry. Once the token expires, sign in again.

| Endpoint | Result |
| --- | --- |
| `POST /auth/register` | Accepts `name`, `email`, and `password`. Returns public identity (`id`, `name`, `email`), or `409` for a duplicate email. |
| `POST /auth/login` | Accepts `email` and `password`. Returns the access token, token type, and lifetime in seconds, or `401` for incorrect credentials. |
| `GET /auth/me` | Returns the public identity for a valid `Authorization: Bearer <token>` header, or `401`. |

## GitHub connection and projects

1. Register a [GitHub App](https://github.com/settings/apps/new) for development. Set its callback URL to `http://localhost:3000/github/callback` (or `FRONTEND_ORIGIN` followed by `/github/callback`). Disable webhooks. Keep user access tokens expiring and grant repository permissions **Metadata: Read-only**, **Issues: Read-only**, and **Contents: Read-only**. For existing installations, approve the new Contents permission and reconnect GitHub.
2. Install the app on the repositories you want to use. The picker shows repositories the connected GitHub user can access through that installation. An organization owner may need to install or approve the app.
3. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `GITHUB_TOKEN_KEY` in `backend/.env`. Use the GitHub App client ID and generated client secret from its settings. From `backend/`, generate a separate encryption key with `uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Keep the key stable across restarts. Changing it requires users to reconnect. Apply `uv run alembic upgrade head` and restart FastAPI.
4. Sign in and allow the GitHub popup to complete authorization. Browse repositories, select one, and create a project. Select the project to browse open or closed issues. GitHub access tokens expire after eight hours. Use **Reconnect GitHub** after expiry or revocation.

Disconnect removes the stored credential and attempts to revoke that token at GitHub. If GitHub cannot confirm revocation, you can revoke access from your GitHub settings. Explicit disconnect deletes all your local snapshots and indexes. Your projects remain available for listing or deletion. Reconnect and index each project again to search it. Project deletion removes that project and its artifacts. Neither operation changes GitHub source.

The backend uses GitHub's API for repository and issue data and shares that client with the in-process FastMCP `list_issues` and `get_issue` tools. Each issue request checks ResolveAI project ownership and current GitHub repository access. The hosted callback contains an OAuth code in its query string. If you put the frontend behind a proxy, omit query strings from access logs on the callback path.

## Repository indexing and hybrid search

Set `GEMINI_API_KEY` in `backend/.env` and restart FastAPI. Keep this key out of frontend configuration and Git. The backend can start without it, but indexing and semantic search require it.

```dotenv
GEMINI_API_KEY=replace-with-your-key
EMBEDDING_MODEL=gemini-embedding-2
EMBEDDING_DIMENSIONS=768
```

**Data sharing** — Indexing sends source chunks, file paths and symbol names to Google’s Gemini API, including private repository code. Search sends the query. Only index repositories you are authorized to share. API quotas and charges may apply. Disconnect removes local artifacts and cannot retract requests already sent.

Select a connected project and choose **Index repository**. For existing MiniLM projects, replace any old model override and choose **Refresh repository** once to rebuild the vectors. Changing dimensions also requires a refresh. The project panel polls every two seconds while indexing. Once ready, it shows the indexed commit and file and chunk counts. Choose **Refresh repository** after upstream changes.

Run one FastAPI process. Each background job uses an independent database session. Builds run one at a time. Delete and disconnect wait for an active build to finish. A restart marks interrupted builds failed so they can be retried. No worker or external vector server is required.

### API

Open [FastAPI docs](http://127.0.0.1:8000/docs) and authorize with the access token returned by `POST /auth/login`. Use a project UUID from `GET /projects`. The following paths are relative to `/projects/{project_id}`.

| Method | Path | Behavior |
| --- | --- | --- |
| POST | `/index` | Queue the first build or retry a failed first build. Returns 202. |
| POST | `/refresh` | Check the default branch and rebuild a changed or incomplete index. Returns 202. |
| GET | `/index/status` | Inspect the latest job, error, active SHA, counts and timestamp. |
| POST | `/search` | Send `{"query":"Where is the password checked?","top_k":5}`. Results include the full SHA, path, symbol, source text, 1-based inclusive range and RRF score. |
| GET | `/source` | Supply `commit_sha`, `file_path`, `start_line` and `end_line` from a hit. Returns the original decoded source range. |

A duplicate build or search before indexing returns 409. A retired commit returns 410 when another snapshot is active. Check status after a 202 response. A failed refresh leaves the last successful SHA searchable. The SHA identifies the indexed code and can lag GitHub until the next successful refresh. Search and source reads require current GitHub access, including when an index exists locally. Reconnect after token expiry.

### Storage and ranking

- Git clones the default branch into a shallow bare repository for each new snapshot. Git reads blobs by object ID without checking out files, running repository code or fetching submodules. The backend verifies HEAD before publication. An unchanged SHA and matching configuration reuse a healthy index.
- Tracked Python files include tests. The filter skips dependency, generated and build directories, symlinks, binary files, undecodable text and oversized files. AST chunks retain decorators and qualified method names. Invalid Python falls back to line windows. Individual lines that exceed the token budget are omitted from search to preserve exact line boundaries. Read them through the source endpoint for eligible files.
- Chroma stores Gemini vectors locally and uses cosine similarity. The backend sends up to 32 separate inputs per batch using [Gemini code retrieval formatting](https://ai.google.dev/gemini-api/docs/embeddings). BM25+ with zero delta ranks identifiers and their component words. Its token corpus persists as JSON. Each method returns up to 20 candidates by default. Reciprocal Rank Fusion adds `1 / (60 + rank)` per list using one-based ranks, merges identical chunks and returns five by default. Scores describe ranking, not confidence. Hits are checked against the Git blob before returning them.
- PostgreSQL stores snapshot state. Source, vectors and tokens live under `backend/data/` by project and snapshot UUID. Treat these files as private plaintext. Keep storage paths stable and outside version control. Set paths, limits, token budget, overlap and ranking parameters in `backend/.env` using `backend/.env.example`. The default limits are 1 MiB per Python file, 256 MiB total tracked regular files (checked after cloning), 50,000 chunks, and 220 estimated tokens per chunk. Chunking estimates token counts locally from word and punctuation counts and UTF-8 length.
- A changed SHA or chunking configuration triggers a complete rebuild. The active snapshot switches in a database transaction after validation. Old artifacts are removed, so only the current snapshot can be read. Allow disk space for both copies during refresh. Before changing storage roots or downgrading past migration 0003, disconnect to clean up local data.

## Verification

With PostgreSQL running, run the backend tests from `backend/`. Replace the password placeholder with your local password, or use a separate PostgreSQL test database. Tests use a disposable, randomly named schema and leave the application's tables alone.

```sh
uv run alembic check
TEST_DATABASE_URL='postgresql+psycopg://resolveai:<local-password>@127.0.0.1:5432/resolveai' uv run pytest
```

Tests use temporary Git repositories, mocked GitHub and Gemini responses, and real local Chroma. They require no API keys and make no live provider requests.

For a live private access check, select an authorized private Python repository, index it, search for a known function and compare the returned source with GitHub at that exact SHA. Refresh once without changes, then again after an upstream commit. Verify the old SHA no longer resolves, disconnect, reconnect and confirm the project needs indexing again.

From `frontend/`, run `npm run typecheck` and `npm run build`. In the browser, verify signup, duplicate-email handling, an incorrect password, sign-in with the saved name, sign-out, and a reload of the signed-in page. Backend tests mock GitHub. For a live check with the development GitHub App, connect and browse repositories, create a project, switch between open and closed issues, disconnect, and delete the project. Sign in with a second ResolveAI account and verify its project list excludes the first account’s project.

Run `docker compose down` from the repository root to stop PostgreSQL. The named volume keeps the account data across restarts.
