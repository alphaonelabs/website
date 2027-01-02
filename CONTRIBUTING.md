# Contributing to Alpha One Labs

Thank you for helping! Everything lives in this one repository, so the steps are the same for every project.

## Workflow

1. **Find or open an issue.** Look for [`good first issue`](https://github.com/alphaonelabs/website/issues?q=is%3Aopen+is%3Aissue+label%3A%22good+first+issue%22) to start. Pull requests should link the issue they solve.
2. **Fork and branch.** Fork this repo, then create a branch from `main`.
3. **Work in one project folder.** Keep each PR focused on a single project (`learn/`, `botlab/`, ...). Checks run only for the folders you touch.
4. **Test locally.** Follow the README in the project's folder. For Cloudflare Worker projects, `npx wrangler dev` runs the site locally.
5. **Open a PR** with a clear title and a short description of what changed and how you tested it. Screenshots help for UI changes.
6. **Get a peer review.** Another contributor must review and approve your PR before a maintainer looks at it. Share the link in our [Slack](https://join.slack.com/t/alphaonelabs/shared_invite/zt-3glzypiib-8Lq~UZwWvcCFAjeG5uwcPg) and ask for a reviewer, and review someone else's PR in return. Approved PRs get the `peer reviewed` label automatically. New commits clear earlier approvals, so ask for another look after you push changes.

## Where should my change go?

- Most product work belongs in **`learn/`**, our live platform.
- **`website-django/` is retired. Please don't open PRs for it**, including tests, docs and dependency updates. They will be closed.
- Want to start a new project? Open a discussion first. Once agreed, a folder with a `wrangler.toml` deploys automatically to `<folder>.alphaonelabs.com`.

## GSoC applicants

See [gsoc.alphaonelabs.com](https://gsoc.alphaonelabs.com) and the [project ideas](https://gsoc.alphaonelabs.com/ideas). Priority goes to applicants with at least five merged PRs.

## Code of Conduct

By taking part you agree to our [Code of Conduct](CODE_OF_CONDUCT.md).
