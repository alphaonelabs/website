// Forms and detail sections for each activity type, driven by /api/activity-types.
(function () {
  let request = null;
  function load() {
    if (!request) {
      request = fetch('/api/activity-types')
        .then(r => { if (!r.ok) throw new Error('Could not load activity types'); return r.json(); })
        .then(d => d.types)
        .catch(e => { request = null; throw e; });
    }
    return request;
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  const INPUT = 'w-full rounded-lg border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 px-3 py-2 text-sm';

  async function renderInputs(box, type, values) {
    const types = await load();
    const schema = types[type] || types.other;
    box.replaceChildren(...schema.fields.map(f => {
      const wrap = el('div');
      const label = el('label', 'block text-sm font-medium mb-1', f.label + (f.private ? ' (members only)' : ''));
      const long = f.kind === 'list' || f.kind === 'textarea';
      const input = el(long ? 'textarea' : 'input', INPUT);
      input.id = label.htmlFor = 'tc-' + f.key;
      input.dataset.key = f.key;
      if (long) input.rows = 3;
      else input.type = { number: 'number', url: 'url', datetime: 'datetime-local' }[f.kind] || 'text';
      if (f.kind === 'number') input.min = 1;
      const value = (values || {})[f.key];
      input.value = Array.isArray(value) ? value.join('\n') : (value || '');
      wrap.append(label, input);
      return wrap;
    }));
  }

  function collect(box) {
    const out = {};
    box.querySelectorAll('[data-key]').forEach(i => {
      if (i.value.trim()) out[i.dataset.key] = i.value.trim();
    });
    return out;
  }

  async function renderDetail(box, activity) {
    const types = await load();
    const schema = types[activity.type] || types.other;
    const config = activity.type_config || {};
    const nodes = [];
    schema.fields.forEach(f => {
      const value = config[f.key];
      // The video itself is already shown by the player on the page.
      if (value === undefined || f.key === 'video_url') return;
      const block = el('div', 'mb-4');
      block.append(el('h3', 'font-extrabold text-sm mb-1', f.label.replace(/ \(one .*\)$/, '')));
      if (Array.isArray(value)) {
        const list = el('ul', 'list-disc pl-5');
        value.forEach(v => list.append(el('li', '', v)));
        block.append(list);
      } else if (f.kind === 'url' && /^https?:\/\//i.test(value)) {
        const link = el('a', 'underline break-all', value);
        Object.assign(link, { href: value, target: '_blank', rel: 'noopener noreferrer' });
        block.append(link);
      } else {
        const text = f.kind === 'datetime' ? String(value).replace('T', ' ') : String(value);
        block.append(el('p', 'whitespace-pre-wrap', text));
      }
      nodes.push(block);
    });
    if (nodes.length) nodes.unshift(el('h2', '', schema.heading));
    box.replaceChildren(...nodes);
  }


async function renderQuizzes(box, activity) {
  box.replaceChildren();
  if (activity.type !== 'course') return;

  const res = await fetch('/api/activities/' + encodeURIComponent(activity.id) + '/quizzes');
  if (!res.ok) return;

  const quizzes = (await res.json()).quizzes || [];
  if (!quizzes.length) return;

  const list = el('ul', 'list-disc pl-5');

  quizzes.forEach(q => {
    const item = el('li');
    const quizLink = el('a', 'underline', q.title);
    quizLink.href = '/quizzes?id=' + encodeURIComponent(q.id);

    item.append(
      quizLink,
      document.createTextNode(
        ' (' + q.question_count +
        (q.question_count === 1 ? ' question)' : ' questions)')
      )
    );

    list.append(item);
  });

  const link = el('a', 'underline', 'Go to quizzes');
  link.href = '/quizzes';

  box.replaceChildren(el('h2', '', 'Course quizzes'), list, link);
}

window.ActivityTypes = { load, renderInputs, collect, renderDetail, renderQuizzes };
})();
