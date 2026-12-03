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

- Apply the migrations locally (including the Google OAuth schema):

```bash
wrangler d1 migrations apply education_db --local
```

### Setup Environment Variables

This project requires environment variables for encryption and authentication.

- For Local Development

Copy the safe example, then replace the placeholders:

```
cp .dev.vars.example .dev.vars
```

Generate separate high-entropy values for `ENCRYPTION_KEY` and `JWT_SECRET`
with `openssl rand -hex 32` (run it twice). Preserve the existing
`ENCRYPTION_KEY` whenever the D1 database contains encrypted data; replacing it
will make that data and its blind-index lookups unreadable. `.dev.vars` is
ignored by Git. Keep real credentials out of `.dev.vars.example` and commits.

Google sign-in uses an OAuth 2.0 authorization-code flow with PKCE. Create a
Google OAuth client of type **Web application** and register
`http://localhost:8787/api/auth/google/callback` as an authorized redirect URI.
Add your Google account as a test user while the OAuth consent screen is in
testing mode. For production, register
`https://<your-learn-domain>/api/auth/google/callback` as an authorized redirect
URI in Google Cloud Console and set `GOOGLE_REDIRECT_URI` to the exact same URL.

- For Production
Use Wrangler secrets:

```bash
wrangler secret put ENCRYPTION_KEY
wrangler secret put JWT_SECRET
wrangler secret put SENTRY_DSN
wrangler secret put GOOGLE_CLIENT_ID
wrangler secret put GOOGLE_CLIENT_SECRET
wrangler secret put GOOGLE_REDIRECT_URI
```

Apply the D1 migration to the production database before enabling the new
callback:

```bash
wrangler d1 migrations apply education_db --remote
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
http://localhost:8787
```

### Run Frontend

The homepage and several other pages contain Worker-rendered template tags. Run
the Worker to preview them; opening `public/index.html` directly or using
`npx serve public` displays those tags without rendering them.

```bash
wrangler dev
```

Open the local Worker URL:

```bash
http://localhost:8787
```
## API Endpoints

### Authentication

| Method | Endpoint | Description |
|----------|----------|-------------|
| POST | /api/register | Register a new user |
| POST | /api/login | Authenticate and return token |
| GET | /api/auth/google | Start Google signup/login |
| GET | /api/auth/google/callback | Validate Google response and sign in |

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

Google sign-in must start on the configured callback origin. Existing sessions are
kept; returned sign-ins require a browser transaction that expires after 10 minutes.
Third-party Google emails without a Workspace `hd` claim cannot automatically
link an existing account; use the existing password login instead. Previously
linked accounts continue to sign in by Google subject.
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
