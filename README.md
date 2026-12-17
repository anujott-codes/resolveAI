# ResolveAI

ResolveAI is a conversational GitHub workspace in development. Phase 1 provides account registration, login, and a protected identity endpoint. GitHub integration and the chat workspace are not part of this phase.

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

## Verification

With PostgreSQL running, run the backend tests from `backend/`. Replace the password placeholder with your local password, or use a separate PostgreSQL test database. Tests use a disposable, randomly named schema and leave the application's tables alone.

```sh
uv run alembic check
TEST_DATABASE_URL='postgresql+psycopg://resolveai:<local-password>@127.0.0.1:5432/resolveai' uv run pytest
```

From `frontend/`, run `npm run typecheck` and `npm run build`. In the browser, verify signup, duplicate-email handling, an incorrect password, sign-in with the saved name, sign-out, and a reload of the signed-in page.

Run `docker compose down` from the repository root to stop PostgreSQL. The named volume keeps the account data across restarts.
