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

Paid checkout also needs two Stripe secrets:

```bash
wrangler secret put STRIPE_SECRET_KEY
wrangler secret put STRIPE_WEBHOOK_SECRET
```

To get `STRIPE_WEBHOOK_SECRET`, add a webhook endpoint in the Stripe Dashboard:

- URL: `https://YOUR_DOMAIN/api/stripe/webhook`
- Events: `checkout.session.completed` and `checkout.session.async_payment_succeeded`

The endpoint returns 503 until the secret is set.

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

### Blog

| Method | Endpoint | Description |
|----------|----------|-------------|
| POST | /api/blog/posts | Write a post (`status` can be `draft`, `published` or `archived`; it defaults to `draft`) |
| GET | /api/blog/posts | List published posts (public; optional `limit`, `offset` and `tag`; `mine=1` lists your own posts, drafts included) |
| GET | /api/blog/posts/:slug | Read one post by its slug (drafts and archived posts are only visible to their author) |
| PATCH | /api/blog/posts/:id | Edit your own post by its id |
| DELETE | /api/blog/posts/:id | Delete your own post by its id (admins can delete any) |
| POST | /api/blog/posts/:id/comments | Comment on a published post (optional `parent_id` replies to a comment; replies go one level deep). Comments wait for approval, except those by the post's author or an admin |
| GET | /api/blog/posts/:id/comments | List approved comments (public; optional `limit` and `offset`). You also see your own pending comments. The post's author and admins see all, and `can_moderate` tells you which you are |
| POST | /api/blog/comments/:id/approve | Approve a comment (the post's author or an admin) |
| DELETE | /api/blog/comments/:id | Delete a comment and its replies (the comment's author, the post's author or an admin) |
| GET | /api/blog/tags | The most used tags on published posts, with counts (public) |

Posts include `reading_minutes` (about 200 words a minute). Pages: `/write` (write, publish and manage your posts, approve comments), `/blog` (also lists posts written here) and `/blog/<slug>` (shows a post written here, with comments).
