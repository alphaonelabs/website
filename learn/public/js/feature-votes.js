(function () {
  const $ = (id) => document.getElementById(id);
  const form = $('fs-form');
  const token = localStorage.getItem('edu_token');
  const CATEGORIES = ['learning', 'classroom', 'community', 'accessibility', 'platform', 'other'];
  const STATUSES = ['open', 'under_consideration', 'planned', 'completed', 'rejected'];
  let items = [], isAdmin = false, editing = null;

  const label = (v) => v.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase());
  const esc = (v) => String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  const options = (list, selected) => list.map((v) =>
    `<option value="${v}" ${v === selected ? 'selected' : ''}>${label(v)}</option>`).join('');
  const say = (text, bad) => {
    $('fs-message').textContent = text;
    $('fs-message').className = 'mb-3 text-sm ' + (bad ? 'text-red-600 dark:text-red-400' : 'text-teal-600 dark:text-teal-300');
  };

  async function api(path, method = 'GET', body) {
    if (method !== 'GET' && !token) {
      sessionStorage.setItem('post_login_redirect', '/feature-votes');
      location.href = '/login';
      throw new Error('Sign in to continue');
    }
    const headers = { 'Content-Type': 'application/json' };
    if (token) headers.Authorization = 'Bearer ' + token;
    const res = await fetch('/api/feature-suggestions' + path, { method, headers, body: body && JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || 'Request failed');
    return data;
  }

  async function load() {
    $('fs-list').textContent = 'Loading suggestions...';
    const query = new URLSearchParams({ sort: $('fs-sort').value, category: $('fs-category').value, status: $('fs-status').value });
    try {
      const data = await api('?' + query);
      items = data.suggestions;
      isAdmin = data.is_admin;
      render();
    } catch (e) {
      $('fs-list').textContent = '';
      say(e.message, true);
    }
  }

  const voteButton = (s, value, text, count) => `
    <button data-act="vote" data-value="${value}" aria-pressed="${s.my_vote === value}"
      class="rounded border border-teal-600 px-3 py-1 text-sm font-bold ${s.my_vote === value ? 'bg-teal-600 text-white' : 'text-teal-600 dark:text-teal-300'}">${text} (${count})</button>`;
  
  function render() {
    $('fs-list').innerHTML = items.map((s) => `
      <article data-id="${esc(s.id)}" class="flex gap-4 rounded-lg border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-800 p-4">
        <div class="flex flex-col gap-2 self-start shrink-0">
          ${voteButton(s, 1, 'Yes', s.yes_count)}
          ${voteButton(s, -1, 'No', s.no_count)}
        </div>
        <div class="min-w-0 flex-1">
          <h3 class="font-bold break-words">${esc(s.title)}</h3>
          <p class="text-sm whitespace-pre-wrap break-words text-gray-600 dark:text-gray-300">${esc(s.description)}</p>
          <p class="mt-2 text-xs text-gray-500">${label(s.category)} · ${label(s.status)} · ${esc(s.created_at.slice(0, 10))}</p>
          <div class="mt-2 flex flex-wrap gap-3 text-xs">
            ${s.can_modify ? '<button data-act="edit">Edit</button><button data-act="delete" class="text-red-600">Delete</button>' : ''}
            ${isAdmin ? `<select data-act="status" aria-label="Status" class="bg-white dark:bg-gray-800">${options(STATUSES, s.status)}</select>` : ''}
          </div>
        </div>
      </article>`).join('') || '<p class="text-gray-500">No suggestions match yet.</p>';
  }

  async function run(task, message) {
    try {
      await task();
      await load();
      say(message);
    } catch (e) {
      say(e.message, true);
    }
  }

  $('fs-list').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-act]');
    if (!button) return;
    const item = items.find((s) => s.id === button.closest('article').dataset.id);
    const act = button.dataset.act;
    if (act === 'vote') {
      button.disabled = true;
      const value = Number(button.dataset.value);
      const remove = item.my_vote === value;
      run(() => api(`/${item.id}/vote`, remove ? 'DELETE' : 'POST', remove ? undefined : { vote: value }),
        remove ? 'Vote removed' : 'Vote saved');
    } else if (act === 'delete' && confirm('Delete this suggestion?')) {
      run(() => api('/' + item.id, 'DELETE'), 'Suggestion deleted');
    } else if (act === 'edit') {
      editing = item.id;
      ['title', 'description', 'category'].forEach((k) => { form.elements[k].value = item[k]; });
      $('fs-panel').open = true;
      form.elements.title.focus();
    }
  });

  $('fs-list').addEventListener('change', (event) => {
    if (event.target.dataset.act !== 'status') return;
    const id = event.target.closest('article').dataset.id;
    run(() => api('/' + id, 'PATCH', { status: event.target.value }), 'Status updated');
  });

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const body = Object.fromEntries(new FormData(form));
    run(async () => {
      await api(editing ? '/' + editing : '', editing ? 'PATCH' : 'POST', body);
      form.reset();
      $('fs-panel').open = false;
    }, editing ? 'Suggestion updated' : 'Suggestion submitted');
  });
  form.addEventListener('reset', () => { editing = null; });

  form.elements.category.innerHTML = options(CATEGORIES);
  $('fs-category').innerHTML = '<option value="">All categories</option>' + options(CATEGORIES);
  $('fs-status').innerHTML = '<option value="">All statuses</option>' + options(STATUSES);
  ['fs-sort', 'fs-category', 'fs-status'].forEach((id) => $(id).addEventListener('change', load));
  load();
})();