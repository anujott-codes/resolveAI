# ResolveAI

ResolveAI is a conversational GitHub workspace in development. Register and sign in, connect GitHub, create a project from an accessible repository, browse its issues, index Python code, and investigate issues in persistent chats, review cited code and copy proposed diffs. You can separately approve issue comments or label changes.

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

1. Register a [GitHub App](https://github.com/settings/apps/new) for development. Set its callback URL to `http://localhost:3000/github/callback` (or `FRONTEND_ORIGIN` followed by `/github/callback`). Disable webhooks. Keep user access tokens expiring and grant repository permissions **Metadata: Read-only**, **Issues: Read-only**, and **Contents: Read-only**. To enable approved comments and label changes, grant **Issues: Read and write**. Keep Contents read-only. Approve changed permissions on existing installations and reconnect GitHub. Read-only installations can still investigate issues.
2. Install the app on the repositories you want to use. The picker shows repositories the connected GitHub user can access through that installation. An organization owner may need to install or approve the app.
3. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `GITHUB_TOKEN_KEY` in `backend/.env`. Use the GitHub App client ID and generated client secret from its settings. From `backend/`, generate a separate encryption key with `uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Keep the key stable across restarts. Changing it requires users to reconnect. Apply `uv run alembic upgrade head` and restart FastAPI.
4. Sign in and allow the GitHub popup to complete authorization. Browse repositories, select one, and create a project. Select the project to browse open or closed issues. GitHub access tokens expire after eight hours. Use **Reconnect GitHub** after expiry or revocation.

Disconnect removes the stored credential and attempts to revoke that token at GitHub. If GitHub cannot confirm revocation, you can revoke access from your GitHub settings. Explicit disconnect deletes all your local snapshots and indexes. Your projects remain available for listing or deletion. Saved chats and checkpoints stay locked until the same GitHub account reconnects and repository access is verified. Disconnect invalidates pending actions. Reconnect and index each project again to search it. Project deletion removes that project and its artifacts. Neither operation changes GitHub source.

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

## Investigations

Run `uv sync --locked` and `uv run alembic upgrade head` in `backend/`, then restart FastAPI. Use the existing `GEMINI_API_KEY` with access to embeddings and a Gemini model supporting function calls and structured responses. An existing healthy Phase 3 index can be reused.

Select an indexed project. Enter a question under **Chats** or choose **Investigate** beside an issue, optionally add instructions, and send. **Clear** removes the issue for the next turn. Numbered source links open GitHub at the exact indexed commit and lines. The original one-shot investigation API remains available for independent requests.

**Data sharing** — Gemini receives the question, selected or requested issue text, file paths and retrieved excerpts, potentially including private code. Only use data you are authorized to share. Multiple model calls and search embeddings can incur charges. Keep credentials out of questions and repository contents.

Send an authenticated `POST /projects/{project_id}/investigate` with a JSON body containing a nonblank `query` (up to 4,000 characters), a positive `issue_number`, or both. For example, to focus an investigation on one symptom, send

```json
{"issue_number": 42, "query": "Which validation branch rejects this input, and what should change?"}
```

The response has `answer`, `commit_sha`, `citations`, `warnings` and a status of `completed`, `partial` or `insufficient_evidence`. Each citation includes its `id`, `commit_sha`, `file_path`, `start_line` and `end_line`. Pass the last four fields to the existing source endpoint to check it. Index first on 409. Retry against the new snapshot on 410. Check GitHub issue access on 502, provider configuration or availability on 503, and try a narrower question on 504.

One LangGraph agent chooses among hybrid search, filtered Python path listing, exact range reads and the existing FastMCP issue tools. The server checks repository access, binds the tools to one project and pins the active snapshot. A final model call without tools composes the answer from collected results. The backend checks evidence IDs, exact quotes and full source ranges against Git before returning citations. It drops unsupported references and labels proposed changes and inferred explanations separately.

| Setting | Default | Purpose |
| --- | --- | --- |
| `LLM_MODEL` | `gemini-3.8-flash` | Investigation model, independent of embeddings |
| `LLM_TEMPERATURE` | Unset | Optional for models with adjustable sampling. Leave unset for Gemini 3.8 Flash. |
| `AGENT_MAX_ITERATIONS` | 6 | Model decision rounds before final synthesis |
| `AGENT_MAX_TOOL_CALLS` | 12 | Includes fetching the selected issue and repeated calls |
| `AGENT_TIMEOUT_SECONDS` | 120 | Overall investigation deadline |
| `AGENT_MAX_READ_LINES` | 150 | Maximum inclusive source range per read |

### Limitations

- Exact quotes establish that cited text exists. A model can still misinterpret code, overstate a cause, or miss relevant files. Review each explanation against its citations and test proposed edits manually. ResolveAI never applies changes, runs repository code or writes to GitHub during investigation.
- The indexed SHA may lag GitHub. Issues are fetched live and may describe a different revision. Refresh when needed. An investigation stops if its snapshot is replaced.
- File discovery covers eligible Python paths. Source reads can reject empty or undecodable files. The agent limits issue bodies to 8,000 characters, path pages to 50 names and hybrid search to at most five hits per call. Large ranges may require narrower reads. Timeouts or provider failures can prevent synthesis even after tools succeeded.

## Persistent conversations (Phase 5)

Migration `0004` adds chats, ordered messages and pending actions. On startup FastAPI initializes the LangGraph PostgreSQL saver in the same database. Its four library-managed tables require schema creation privileges and are excluded from Alembic comparisons. Run one FastAPI process. Restarting marks interrupted replies incomplete and in-flight GitHub writes uncertain.

Each chat UUID identifies one authorized LangGraph thread. PostgreSQL messages are the permanent history. The conversation graph checkpoints recent completed exchanges, issue numbers, prior suggestions and commit-specific references. It rebuilds missing context from history. The inner investigation graph keeps tool outputs and temporary model messages out of checkpoints. Gemini receives recent context as well as the current question and relevant code. Treat the database and backups as sensitive because they include conversation text, private snippets and proposed edits.

| Backend setting | Default | Purpose |
| --- | --- | --- |
| `CHAT_CONTEXT_TURNS` | 6 | Maximum recent exchanges passed to the model |
| `CHAT_CONTEXT_CHARS` | 16000 | Character budget for serialized previous turns, separate from current evidence |
| `ACTION_TTL_MINUTES` | 15 | Lifetime of a pending approval |

Use the existing Bearer token. All paths below are relative to `/projects/{project_id}/chats`.

| Request | Behavior |
| --- | --- |
| `POST`, `GET` on the collection | Create an empty chat or list chats by recent activity |
| `GET`, `PATCH`, `DELETE /{chat_id}` | Read, rename with `{"title":"New name"}`, or delete the chat and thread |
| `GET /{chat_id}/messages?limit=50&before=101` | Chronological page before an optional exclusive sequence number |
| `POST /{chat_id}/messages` | Stream a turn with a question, issue number or both |
| `GET /{chat_id}/actions` | Retrieve exact approval payloads and their current outcomes |
| `POST /{chat_id}/actions/{action_id}/approve` or `/reject` | Decide one action with an empty request body |

For example, send `{"issue_number":5,"query":"Explain the likely cause"}`, then `{"query":"Walk me through the fix"}`. An omitted issue number inherits the previous selection. Send `"issue_number":null` with a question to clear it. The initial exchange generates a title with a question-based fallback. Manual renames take precedence.

Read the POST response with authenticated fetch. Each SSE frame contains an event name and JSON data followed by a blank line.

```text
event: activity
data: {"message":"Searching repository code"}

event: text_delta
data: {"text":"The function checks the supplied value. [1]"}
```

The stream begins with `message_started`. Activity arrives during tool use. The server validates each complete passage before sending `citation` and `text_delta` events. Delivery depends on provider buffering. Optional `title_updated`, `proposed_change` and `approval_required` events accompany a saved result. Use `message_completed` as the authoritative assistant message. On `error` or connection loss, reload history before retrying. Only one response per chat may run at a time.

**Read-only changes.** The server checks cited ranges and exact original lines against Git, rejects overlaps and generates region diffs in memory. A replacement can include adjacent inserted lines or delete the original lines. Review and test changes manually. Matching the source does not prove a fix is correct. After publishing your own changes to the default branch, refresh the project. Prior answers retain their original SHA. Superseded local snapshots are unavailable and old proposals must be rechecked against new source.

**GitHub approvals.** Select an issue and ask for a comment, an existing label addition or a label removal. Review the exact repository, issue and payload before choosing Approve or Reject. Each label is a separate decision. Only the approval endpoint can dispatch the stored action through FastMCP. Changed destinations, expired approvals, replacement proposals and retired snapshots require a fresh proposal. An unknown outcome can mean GitHub received the request. Check the issue before requesting another write. There is no automatic retry.

Deleting a chat or project removes its checkpoints and message history. Before downgrading below `0004`, delete chats through the app if you also need to remove their library-managed checkpoint records.

## Verification

With PostgreSQL running, run the backend tests from `backend/`. Replace the password placeholder with your local password, or use a separate PostgreSQL test database. Tests use a disposable, randomly named schema and leave the application's tables alone.

```sh
uv run alembic check
TEST_DATABASE_URL='postgresql+psycopg://resolveai:<local-password>@127.0.0.1:5432/resolveai' uv run pytest
```

Tests use temporary Git repositories, mocked GitHub and Gemini responses, a scripted model running through the real LangGraph workflow, and real local Chroma. They require no API keys and make no live provider requests.

For a chat smoke check, investigate an issue, ask for steps and a proposed diff, switch to a second chat, then reopen the original after restarting FastAPI. Check the saved answer, citations and diff. Reject a proposed comment and verify that the issue is unchanged. The automated approval tests mock all remote writes.

For a live private access check, select an authorized private Python repository, index it, search for a known function and compare the returned source with GitHub at that exact SHA. Refresh once without changes, then again after an upstream commit. Verify the old SHA no longer resolves, disconnect, reconnect and confirm the project needs indexing again.

From `frontend/`, run `npm run typecheck`, `node --test tests/chat-stream.test.mjs` (Node 22.18+), and `npm run build -- --webpack`. In the browser, verify signup, duplicate-email handling, an incorrect password, sign-in with the saved name, sign-out, and a reload of the signed-in page. Backend tests mock GitHub. For a live check with the development GitHub App, connect and browse repositories, create a project, switch between open and closed issues, disconnect, and delete the project. Sign in with a second ResolveAI account and verify its project list excludes the first account’s project.

For a deliberate live investigation check, use an authorized public Python project and an issue with an identifiable code path. Verify each citation against the indexed SHA, compare the suggested fix with the source, then submit a separate question without an issue. Check that unsupported claims are identified and that switching projects clears results. Never execute the indexed project.

### Phase 4 smoke check

On 2026-12-20, `uv run pytest -q` passed 50 tests with the test database configured. `uv run alembic check` found no pending operations. Frontend type checking and `npm run build -- --webpack` passed. The default Turbopack worker could not bind a local port in the test environment. A mobile Chromium check used mocked API responses.

The live Gemini check used [python-dotenv issue #776](https://github.com/theskumar/python-dotenv/issues/776) and [snapshot 4fbc6ff](https://github.com/theskumar/python-dotenv/tree/4fbc6ff07215367ece731006855e732d1405992c). The endpoint test used public GitHub data with simulated GitHub sign-in and repository access. The issue response reached its investigation limit and returned a partial answer with citations to the unquoted write in `set_key` and error handling in `set_value`. After tuning the search instructions, a separate graph run on the cached snapshot located the default search behavior in `load_dotenv` and `find_dotenv`. These checks establish behavior for two inputs only. No suggested fix was applied or executed.

Run `docker compose down` from the repository root to stop PostgreSQL. The named volume keeps the account data across restarts.
