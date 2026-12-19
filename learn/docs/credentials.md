# Verifiable credentials (Open Badges 3.0)

When a learner generates a certificate, `learn/` can also issue a signed
Open Badges 3.0 credential. Anyone holding the credential can open its URL and
check it. This document covers how it works, how to configure it, and how to
rotate keys.

## Overview

- Credentials are compact JWS (`typ: vc+jwt`) signed with Ed25519 (EdDSA).
- Each credential has a public id: `{CREDENTIAL_ISSUER_URL}/credentials/<token>`.
- Public keys are published at `/.well-known/jwks.json`.
- Revocation uses a W3C Bitstring Status List at `/status-lists/revocation/1`.
- Issuance never blocks certificate generation. If anything about credentials
  fails or is not configured, the certificate is still created.

## Privacy model

- The learner's name is included only if they tick the consent checkbox and the
  request body contains `include_name: true` exactly.
- Without consent, the subject is a random per-credential `urn:uuid:` id. No
  email address or internal user id appears in a credential.
- The name comes from the self-entered profile name. It is not verified.
- The consent choice applies when the credential is first issued. To change it,
  revoke the credential and generate a new one.
- Credentials are public and portable. Revoking marks a credential revoked for
  anyone who checks it; it cannot recall copies others hold.
- Verification pages, JSON-LD and JWT responses are served `no-store` with
  `X-Robots-Tag: noindex`, and are excluded from page-view counting.
- Deleting an account revokes its active credentials and unlinks them from the
  user, in the same database transaction as the anonymization.

## Configuration

| Name | Kind | Meaning |
|---|---|---|
| `CREDENTIAL_ISSUER_URL` | var | Public origin, no path/query/fragment. `https`, or `http` for localhost. Permanent once credentials exist, because it is part of every credential id. |
| `CREDENTIAL_SIGNING_KEY` | secret | Base64 PKCS#8 Ed25519 private key. |
| `CREDENTIAL_SIGNING_KID` | secret | Id of the signing key. Must appear in the published JWKS. |
| `CREDENTIAL_PUBLIC_JWKS` | secret/var | JSON array of public JWKs. Keep every key that ever signed a credential. |

After first deploy, call `POST /api/init` once to create the credential tables.
Never commit key files or `.dev.vars`.

Issuance is skipped, with a logged warning, unless the signing key actually
matches the published JWK for the configured kid.

## Endpoints

| Endpoint | Auth | Purpose |
|---|---|---|
| `GET /credentials/<token>` | none | HTML page; `Accept: application/json` gives JSON-LD, `application/vc+jwt` gives the JWS. Honors `q` values. |
| `GET /credentials/<token>.json` / `.jwt` | none | Explicit formats. Revoked returns `410`. |
| `GET /.well-known/jwks.json` | none | Published public keys. |
| `GET /status-lists/revocation/1` | none | Signed Bitstring Status List credential. |
| `GET /api/credentials` | learner | The caller's credentials. |
| `POST /api/credentials/<token>/revoke` | holder | Revoke own credential. |
| `GET /api/admin/credentials/health` | admin basic auth | Configuration and key-usage report. |
| `/my-credentials` | learner | Wallet page. |

Unknown or malformed tokens return `404` without distinguishing the cases.

## Verification

Each response re-verifies the stored signature against the published JWKS, checks
`typ`, `kid` and that the payload `id` matches the URL. Verifiers outside this
service should do the same and also check the status list entry in the
credential's `credentialStatus`.

The JWT also carries `iss`, `jti`, `nbf` and `sub` claims. The JSON-LD view omits them.

## Key rotation runbook

Old keys must stay in the JWKS for as long as any credential they signed should
verify. In practice that means indefinitely.

1. Generate a new key with `scripts/generate_signing_key.py` and pick a new, unique kid.
2. Append the new public JWK to `CREDENTIAL_PUBLIC_JWKS`. Keep all existing keys. Deploy.
3. Wait at least 300 seconds, longer if consumers cache the JWKS longer.
4. Set `CREDENTIAL_SIGNING_KID` and `CREDENTIAL_SIGNING_KEY` together in one
   deployment (for example `wrangler deploy --secrets-file <file>`), then delete the file.
   Do not set them with separate `secret put` calls.
5. Call `GET /api/admin/credentials/health`. Expect `ok: true`,
   `signing_key_matches_published: true`, and every kid in `credentials_by_kid`
   marked `published`.
6. Do not remove the old public key.

If a private key is compromised: rotate as above, then decide whether to remove
the compromised public key. Removing it makes every credential it signed
unverifiable. Generating the certificate again will NOT replace such a credential
while it is still active; it returns the existing one. Affected learners must:

1. Open `/my-credentials` and revoke the affected credential. Revocation checks
   ownership only and does not need the removed key.
2. Generate the certificate again from the activity page.
3. Open the new credential's URL and confirm it shows "Signature valid".

## Limitations and open questions

- Revocation is holder-initiated only. There is no admin or host revocation.
- One status list of 131,072 entries. Issuance fails closed when full; the
  health endpoint warns at 80%.
- Proof format is compact JWS. Whether maintainers prefer Data Integrity is open.
- The name is self-entered and unverified.
- Not yet checked against an independent Open Badges validator.