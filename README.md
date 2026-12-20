# ResolveAI

ResolveAI is a conversational GitHub workspace in development. Register and sign in, connect GitHub, create a project from an accessible repository, and browse its issues.

## Local setup

Use Docker with Compose v2, `uv`, Python 3.12, and Node.js 22 LTS or newer with npm. Only PostgreSQL runs in Docker; run FastAPI and Next.js locally.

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

1. Register a [GitHub App](https://github.com/settings/apps/new) for development. Set its callback URL to `http://localhost:3000/github/callback` (or `FRONTEND_ORIGIN` followed by `/github/callback`). Disable webhooks. Keep user access tokens expiring and grant repository permissions **Metadata: Read-only** and **Issues: Read-only**.
2. Install the app on the repositories you want to use. The picker shows repositories the connected GitHub user can access through that installation. An organization owner may need to install or approve the app.
3. Set `GITHUB_CLIENT_ID`, `GITHUB_CLIENT_SECRET`, and `GITHUB_TOKEN_KEY` in `backend/.env`. Use the GitHub App client ID and generated client secret from its settings. From `backend/`, generate a separate encryption key with `uv run python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Keep the key stable across restarts. Changing it requires users to reconnect. Apply `uv run alembic upgrade head` and restart FastAPI.
4. Sign in and allow the GitHub popup to complete authorization. Browse repositories, select one, and create a project. Select the project to browse open or closed issues. GitHub access tokens expire after eight hours. Use **Reconnect GitHub** after expiry or revocation.

Disconnect removes the stored credential and attempts to revoke that token at GitHub. If GitHub cannot confirm revocation, you can revoke access from your GitHub settings. Projects remain available for listing or deletion. Project deletion removes the ResolveAI record.

The backend uses GitHub's API for repository and issue data and shares that client with the in-process FastMCP `list_issues` and `get_issue` tools. Each issue request checks ResolveAI project ownership and current GitHub repository access. The hosted callback contains an OAuth code in its query string. If you put the frontend behind a proxy, omit query strings from access logs on the callback path.

## Verification

With PostgreSQL running, run the backend tests from `backend/`. Replace the password placeholder with your local password, or use a separate PostgreSQL test database. Tests use a disposable, randomly named schema and leave the application's tables alone.

```sh
uv run alembic check
TEST_DATABASE_URL='postgresql+psycopg://resolveai:<local-password>@127.0.0.1:5432/resolveai' uv run pytest
```

From `frontend/`, run `npm run typecheck` and `npm run build`. In the browser, verify signup, duplicate-email handling, an incorrect password, sign-in with the saved name, sign-out, and a reload of the signed-in page. Backend tests mock GitHub. For a live check with the development GitHub App, connect and browse repositories, create a project, switch between open and closed issues, disconnect, and delete the project. Sign in with a second ResolveAI account and verify its project list excludes the first account’s project.

Run `docker compose down` from the repository root to stop PostgreSQL. The named volume keeps the account data across restarts.
