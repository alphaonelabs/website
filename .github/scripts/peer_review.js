// Keeps each open pull request's peer-review state visible:
//   - the "peer reviewed" label is on exactly the PRs with a current approval
//     from someone other than the author;
//   - PRs without one get a single reminder comment (removed once approved);
//   - PRs that get a new reminder are announced in Slack so contributors can pick them up.
// Used by .github/workflows/peer-review-reminder.yml through actions/github-script.

const LABEL = 'peer reviewed';
const LABEL_COLOR = 'D4AF37';
const LABEL_DESCRIPTION = 'Approved by at least one peer (not the author)';
const MARKER = '<!-- peer-review-reminder -->';
const SLACK_INVITE = 'https://join.slack.com/t/alphaonelabs/shared_invite/zt-3glzypiib-8Lq~UZwWvcCFAjeG5uwcPg';
const EXEMPT_USERS = new Set([
  'A1L13N',
  'copilot-swe-agent[bot]',
  'copilot[bot]',
  'github-copilot[bot]',
  'dependabot[bot]',
]);

function isExempt(pr) {
  return EXEMPT_USERS.has(pr.user.login) || pr.head.ref.startsWith('copilot/');
}

// A reviewer's latest APPROVED/CHANGES_REQUESTED/DISMISSED review is their current
// verdict; plain comments don't change it.
function peerApprovers(reviews, author) {
  const latest = new Map();
  for (const review of reviews) {
    const login = review.user && review.user.login;
    if (!login || login === author || review.user.type === 'Bot') continue;
    if (!['APPROVED', 'CHANGES_REQUESTED', 'DISMISSED'].includes(review.state)) continue;
    latest.set(login, review.state);
  }
  return [...latest].filter(([, state]) => state === 'APPROVED').map(([login]) => login);
}

async function ensureLabel(github, repo) {
  try {
    await github.rest.issues.getLabel({ ...repo, name: LABEL });
  } catch (error) {
    if (error.status !== 404) throw error;
    await github.rest.issues.createLabel({ ...repo, name: LABEL, color: LABEL_COLOR, description: LABEL_DESCRIPTION });
  }
}

function reminderBody(pr, channel) {
  const where = channel ? `the **${channel}** channel on [Slack](${SLACK_INVITE})` : `our [Slack](${SLACK_INVITE})`;
  return [
    MARKER,
    '## 👀 Peer review needed',
    '',
    `Hi @${pr.user.login}! This pull request doesn't have a **peer review** yet.`,
    '',
    'Before a maintainer reviews it, another contributor needs to review and approve it:',
    '',
    `- Share the link in ${where} and ask for a reviewer.`,
    '- Offer to review someone else\'s PR in return — that\'s how the queue keeps moving.',
    `- Once a peer approves, this PR gets the \`${LABEL}\` label and this comment is removed.`,
    '',
    'New commits clear existing approvals, so ask your reviewer to take another look after pushing changes.',
  ].join('\n');
}

async function notifySlack(core, pr) {
  const webhook = process.env.SLACK_PEER_REVIEW_WEBHOOK;
  if (!webhook) return;
  const text = `:eyes: *Peer review wanted:* <${pr.html_url}|#${pr.number} ${pr.title.replace(/[<>&]/g, '')}> by ${pr.user.login}. Reply in a thread if you're taking it.`;
  const response = await fetch(webhook, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text, unfurl_links: false }),
  });
  if (!response.ok) core.warning(`Slack webhook returned ${response.status}`);
}

async function currentApprovers(github, repo, pr) {
  const reviews = await github.paginate(github.rest.pulls.listReviews, { ...repo, pull_number: pr.number, per_page: 100 });
  return peerApprovers(reviews, pr.user.login);
}

// Another run may have removed the label or comment first; that's the result we want.
async function ignoreMissing(promise) {
  try {
    await promise;
  } catch (error) {
    if (error.status !== 404) throw error;
  }
}

// Brings the label and reminder in line with the current reviews. Returns whether it
// changed anything, and whether it posted a new reminder.
async function reconcile({ github, repo, pr, hasPeerReview }) {
  let changed = false;
  let reminded = false;
  const issue = { ...repo, issue_number: pr.number };
  const labels = await github.paginate(github.rest.issues.listLabelsOnIssue, { ...issue, per_page: 100 });
  const labelled = labels.some((label) => label.name === LABEL);

  if (hasPeerReview && !labelled) {
    await ensureLabel(github, repo);
    await github.rest.issues.addLabels({ ...issue, labels: [LABEL] });
    changed = true;
  } else if (!hasPeerReview && labelled) {
    await ignoreMissing(github.rest.issues.removeLabel({ ...issue, name: LABEL }));
    changed = true;
  }

  if (isExempt(pr)) return { changed, reminded };

  const comments = await github.paginate(github.rest.issues.listComments, { ...issue, per_page: 100 });
  const reminder = comments.find((c) => c.user && c.user.login === 'github-actions[bot]' && c.body.includes(MARKER));
  if (hasPeerReview && reminder) {
    await ignoreMissing(github.rest.issues.deleteComment({ ...repo, comment_id: reminder.id }));
    changed = true;
  } else if (!hasPeerReview && !reminder) {
    await github.rest.issues.createComment({ ...issue, body: reminderBody(pr, process.env.SLACK_PEER_REVIEW_CHANNEL) });
    changed = true;
    reminded = true;
  }
  return { changed, reminded };
}

async function syncPullRequest({ github, core, repo, pr, announce }) {
  if (pr.state !== 'open' || pr.draft) {
    core.info(`#${pr.number} is ${pr.draft ? 'a draft' : pr.state}, skipping`);
    return;
  }

  // Runs for the same PR can overlap, so after any change read the reviews again
  // and repeat until nothing needs changing.
  let approvers = [];
  let reminded = false;
  for (let attempt = 0; attempt < 3; attempt += 1) {
    approvers = await currentApprovers(github, repo, pr);
    const result = await reconcile({ github, repo, pr, hasPeerReview: approvers.length > 0 });
    reminded = reminded || result.reminded;
    if (!result.changed) break;
  }

  // Only a new reminder is announced, so later pushes to the same PR stay quiet.
  if (announce && reminded && !approvers.length) await notifySlack(core, pr);
  core.info(approvers.length ? `#${pr.number} approved by ${approvers.join(', ')}` : `#${pr.number} has no peer review yet`);
}

module.exports = async ({ github, context, core }) => {
  const repo = context.repo;
  const run = context.payload.workflow_run;
  let prs = [];
  if (run && !run.head_repository) {
    core.info('The head repository no longer exists, skipping');
  } else if (run) {
    // "Pull Request Event" ran for this branch. Look the PR up here instead of taking
    // anything from that run, which a fork controls.
    const head = `${run.head_repository.owner.login}:${run.head_branch}`;
    prs = await github.paginate(github.rest.pulls.list, { ...repo, state: 'open', head, per_page: 100 });
  } else {
    prs = await github.paginate(github.rest.pulls.list, { ...repo, state: 'open', per_page: 100 });
  }
  // A manual run covers every open PR, so it stays out of Slack, and so do reviews.
  const announce = Boolean(run) && run.event === 'pull_request';

  // The check stays green either way: an approval arrives through a separate run,
  // so a red result here would linger after the PR was approved.
  for (const pr of prs) {
    try {
      await syncPullRequest({ github, core, repo, pr, announce });
    } catch (error) {
      core.warning(`#${pr.number}: ${error.message}`);
    }
  }
};

module.exports.peerApprovers = peerApprovers;
