# AlphaOneLabs Education Platform

## Project Overview

Alpha One Labs is an education platform designed to facilitate both learning and teaching. The platform provides a comprehensive environment where educators can create and manage courses, while students can learn, collaborate, and engage with peers. With features like study groups, peer connections, and discussion forums, we aim to create a collaborative learning environment that goes beyond traditional online education.

## Tech Stack

- Frontend: HTML,Tailwind CSS 
- Backend: Python (Cloudflare Worker)
- Database: Cloudflare D1 (SQLite)

## Set Up Instructions

### Prerequisites

Make sure you have installed:
 - Node.js
 - Wrangler CLI

Install Wrangler:

```bash
npm install -g wrangler
```

### Clone the Repository

```bash
git clone https://github.com/alphaonelabs/website.git
cd website/learn
```

### Login to Cloudflare (One time)

```bash
wrangler login
```

### Setup Database (D1)

- Create Database:

```bash
wrangler d1 create education_db
```

- Add the generated database_id to your wrangler.toml:

```toml
[[d1_databases]]
binding = "DB"
database_name = "education_db"
database_id = "YOUR_DATABASE_ID"
```

- Apply Schema:

```bash
wrangler d1 execute education_db --file=schema.sql
```

### Setup Environment Variables

This project requires environment variables for encryption and authentication.

- For Local Development

Create a `.dev.vars` file in the project root:

```
ENCRYPTION_KEY=your-dev-encryption-key
JWT_SECRET=your-dev-jwt-secret
SENTRY_DSN=your-sentry-dsn
```

- For Production
Use Wrangler secrets:

```bash
wrangler secret put ENCRYPTION_KEY
wrangler secret put JWT_SECRET
wrangler secret put SENTRY_DSN
```

Or upload all values from an env file after verifying the active Cloudflare account:

```bash
./scripts/upload-vars.sh .env.production --account-id YOUR_ACCOUNT_ID
```

To run with no arguments, add your account ID to `.env.production`:

```
CLOUDFLARE_ACCOUNT_ID=YOUR_ACCOUNT_ID
```

Then run:

```bash
./scripts/upload-vars.sh
```

You can also verify by account name:

```bash
./scripts/upload-vars.sh .env.production --account-name "Your Account Name"
```

Optional Sentry tuning secrets:

```bash
wrangler secret put SENTRY_TRACES_SAMPLE_RATE
wrangler secret put SENTRY_ENVIRONMENT
wrangler secret put SENTRY_RELEASE
```


### Run Backend

```bash
wrangler dev
```

Backend server starts at:

```bash
http://127.0.0.1:8787
```

### Run Frontend

- Open directly

```bash
public/index.html
```

- Use a local server

```bash
npx serve public
```

Frontend Server will start at:

```bash
http://localhost:3000
```
### IndexedDB storage foundation

The reusable native IndexedDB wrapper in `public/js/learn-storage.js` uses the
`learn-local` database at schema version `1`. It is not registered globally;
future features should import and initialize it only when they need local
persistence:

```js
import { openLearnStorage } from "/js/learn-storage.js";

const storage = await openLearnStorage();
await storage.put({ key: "example", value: { ready: true } });
const item = await storage.get("example");
const items = await storage.list();
await storage.delete("example");
await storage.clear();
storage.close();
```

Versioned migrations are supplied as ordered `{ version, migrate }` entries.
Version `1` creates the initial `meta` object store, whose records use a
string `key` property. A later feature must add a higher migration version
instead of changing an existing migration. Migration callbacks must run
synchronously inside the `onupgradeneeded` transaction. Initialization rejects
if a migration fails or returns a promise.

The wrapper reports unavailable IndexedDB with `StorageUnavailableError`,
quota failures with `StorageQuotaError`, initialization or migration failures
with `StorageInitializationError` or `StorageMigrationError`, and transaction
failures with `StorageTransactionError`. It never substitutes an in-memory
store for persistent writes. Credential-like keys and nested credential fields
are rejected, and authentication tokens must remain in the existing
authentication storage.

From `learn/`, install the test dependencies and run the focused suite:

```bash
npm ci
npm run test:indexeddb
```

For browser validation, serve `public/` over HTTP, open DevTools Application >
Storage > IndexedDB, initialize the wrapper from the console, and verify the
`learn-local` database, `meta` store, version upgrades, blocked connections,
private-browsing storage behavior, and quota failures where the browser
supports reproducing them.

## API Endpoints

### Authentication

| Method | Endpoint | Description |
|----------|----------|-------------|
| POST | /api/register | Register a new user |
| POST | /api/login | Authenticate and return token |

### Activities

| Method | Endpoint | Description |
|----------|----------|-------------|
| GET | /api/activities | List activities |
| POST | /api/activities | Create activity |
| GET | /api/activities/:id | Get activity details |
| POST | /api/join | Join activity |

### Dashboard

| Method | Endpoint | Description |
|----------|----------|-------------|
| GET | /api/dashboard | User dashboard |
