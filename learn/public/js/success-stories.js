(function () {
  const form = document.getElementById('story-form');
  const list = document.getElementById('records-list');
  if (!form || !list) return;

  const addButton = document.getElementById('story-add');
  const submitButton = document.getElementById('story-submit');
  const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
  const token = localStorage.getItem('edu_token');
  let user = null;
  try { user = JSON.parse(localStorage.getItem('edu_user') || 'null'); } catch (e) { /* ignore */ }
  let editing = null;

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function button(label, onClick) {
    const node = el('button', 'rounded-lg border border-gray-300 dark:border-gray-600 px-3 py-1 text-sm text-gray-700 dark:text-gray-200 disabled:opacity-50', label);
    node.type = 'button';
    node.addEventListener('click', onClick);
    return node;
  }

  function showMessage(text, isError) {
    const box = document.getElementById('story-message');
    box.textContent = text;
    box.className = 'mb-4 rounded-lg p-4 text-sm ' + (isError
      ? 'bg-red-50 dark:bg-red-900/30 text-red-700 dark:text-red-300'
      : 'bg-teal-50 dark:bg-teal-900/30 text-teal-700 dark:text-teal-300');
  }

  function safeUrl(value) {
    if (!value) return '';
    try {
      const url = new URL(value, window.location.origin);
      return url.protocol === 'https:' || url.protocol === 'http:' ? url.href : '';
    } catch (e) {
      return '';
    }
  }

  async function api(path, method, body) {
    const headers = { Authorization: 'Bearer ' + token };
    if (body) headers['Content-Type'] = 'application/json';
    const res = await fetch(path, { method: method || 'GET', headers, body: body ? JSON.stringify(body) : undefined });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      const error = new Error(data.error || 'Request failed');
      error.status = res.status;
      throw error;
    }
    return data.data || {};
  }

  // Images of unpublished stories need the Authorization header, which <img> cannot send.
  async function loadPrivateImage(img, path) {
    try {
      const res = await fetch(path, { headers: { Authorization: 'Bearer ' + token } });
      if (!res.ok) throw new Error('image');
      img.src = URL.createObjectURL(await res.blob());
    } catch (e) {
      img.remove();
    }
  }

  function storyCard(story, actions) {
    const card = el('article', 'rounded-2xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-800 p-4');
    const meta = el('div', 'flex flex-wrap items-center gap-2 text-xs text-gray-500 dark:text-gray-400 mb-2');
    const avatar = story.author.avatar_url;
    if (avatar && (avatar.startsWith('data:image/') || safeUrl(avatar))) {
      const img = el('img', 'w-6 h-6 rounded-full object-cover');
      img.alt = '';
      img.src = avatar;
      meta.append(img);
    }
    [story.author.name, story.category, story.date, story.status].forEach((value) => {
      if (value) meta.append(el('span', '', value));
    });
    card.append(meta);
    card.append(el('h4', 'font-bold text-gray-900 dark:text-gray-100 break-words', story.title));
    card.append(el('p', 'text-sm text-gray-600 dark:text-gray-300 whitespace-pre-wrap break-words mt-1', story.description));
    if (story.image_url) {
      const img = el('img', 'mt-3 w-full max-w-xs rounded-xl object-cover');
      img.alt = '';
      if (story.image_url.startsWith('/api/')) loadPrivateImage(img, story.image_url);
      else img.src = safeUrl(story.image_url);
      card.append(img);
    }
    const href = safeUrl(story.url);
    if (href) {
      const link = el('a', 'inline-block mt-2 text-sm text-teal-700 dark:text-teal-300 underline', 'View project or certificate');
      link.href = href;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      card.append(link);
    }
    const row = el('div', 'mt-3 flex gap-2');
    row.append(...actions);
    card.append(row);
    return card;
  }

  function openForm(story) {
    editing = story || null;
    form.reset();
    document.getElementById('story-form-title').textContent = story ? 'Edit Success Story' : 'Add Success Story';
    document.getElementById('story-remove-row').className = story && story.image_url ? 'block text-sm' : 'hidden';
    if (story) {
      form.elements.title.value = story.title;
      form.elements.description.value = story.description;
      form.elements.category.value = story.category || 'Other';
      form.elements.url.value = story.url;
      form.elements.image_url.value = story.external_image_url;
    }
    form.classList.remove('hidden');
    form.scrollIntoView({ behavior: 'smooth' });
    form.elements.title.focus();
  }

  function closeForm() {
    editing = null;
    form.reset();
    form.classList.add('hidden');
  }

  function removePublicCard(id) {
    const card = list.querySelector('[data-story-id="' + CSS.escape(id) + '"]');
    if (!card) return;
    card.remove();
    const count = document.getElementById('records-count');
    count.textContent = String(Math.max(0, Number(count.textContent) - 1));
  }

  async function deleteStory(story) {
    if (!window.confirm('Delete "' + story.title + '"? This cannot be undone.')) return;
    try {
      await api('/api/success-stories/' + encodeURIComponent(story.id), 'DELETE');
      removePublicCard(story.id);
      closeForm();
      showMessage('Story deleted.');
      await loadMine();
    } catch (err) {
      showMessage(err.message, true);
    }
  }

  function ownerActions(story) {
    return [button('Edit', () => openForm(story)), button('Delete', () => deleteStory(story))];
  }

  async function loadMine() {
    const data = await api('/api/success-stories/mine');
    const select = form.elements.category;
    if (!select.options.length) {
      data.categories.forEach((name) => select.add(new Option(name, name)));
    }
    const holder = document.getElementById('story-mine');
    holder.replaceChildren(el('h3', 'text-xl font-bold text-gray-900 dark:text-gray-100', 'Your submissions'));
    const unpublished = data.stories.filter((story) => story.status !== 'published');
    unpublished.forEach((story) => holder.append(storyCard(story, ownerActions(story))));
    holder.classList.toggle('hidden', !unpublished.length);

    // Published cards are already server-rendered; only attach the owner actions.
    data.stories.filter((story) => story.status === 'published').forEach((story) => {
      const slot = list.querySelector('[data-story-id="' + CSS.escape(story.id) + '"] [data-story-actions]');
      if (slot && !slot.querySelector('button')) slot.append(...ownerActions(story));
    });
  }

  async function loadModeration() {
    const data = await api('/api/admin/success-stories');
    const holder = document.getElementById('story-moderation');
    holder.replaceChildren(el('h3', 'text-xl font-bold text-gray-900 dark:text-gray-100', 'Awaiting review'));
    data.stories.forEach((story) => {
      const decide = (status) => async (event) => {
        event.target.disabled = true;
        try {
          await api('/api/admin/success-stories/' + encodeURIComponent(story.id), 'PATCH', { status, updated_at: story.updated_at });
          showMessage(status === 'published' ? 'Published. Reload to see it in the list.' : 'Story rejected.');
        } catch (err) {
          showMessage(err.message, true);
        }
        await Promise.all([loadModeration(), loadMine()]).catch((err) => showMessage(err.message, true));
      };
      holder.append(storyCard(story, [button('Approve', decide('published')), button('Reject', decide('rejected'))]));
    });
    holder.classList.toggle('hidden', !data.stories.length);
  }

  function readImage(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(new Error('Could not read the image'));
      reader.readAsDataURL(file);
    });
  }

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const fields = form.elements;
    const body = {
      title: fields.title.value.trim(),
      description: fields.description.value.trim(),
      category: fields.category.value,
      url: fields.url.value.trim()
    };
    if (!body.title) return showMessage('Title is required.', true);
    if (!body.description) return showMessage('Description is required.', true);
    if (body.url && !/^https?:\/\//i.test(body.url)) return showMessage('The link must start with http:// or https://', true);

    const file = fields.image_file.files[0];
    const imageUrl = fields.image_url.value.trim();
    if (file && file.size > MAX_IMAGE_BYTES) return showMessage('Image must be 2 MB or smaller.', true);

    submitButton.disabled = true;
    submitButton.textContent = 'Submitting…';
    try {
      if (file) {
        body.image_data = await readImage(file);
        body.image_type = file.type;
      } else if (fields.remove_image.checked) {
        body.image_url = '';
      } else if (imageUrl !== (editing ? editing.external_image_url : '')) {
        body.image_url = imageUrl;
      }
      const path = '/api/success-stories' + (editing ? '/' + encodeURIComponent(editing.id) : '');
      const result = await api(path, editing ? 'PATCH' : 'POST', body);
      if (editing && result.status === 'published') {
        window.location.reload();
        return;
      }
      if (editing) removePublicCard(editing.id);
      closeForm();
      showMessage('Submitted. It will appear publicly once a moderator approves it.');
      await loadMine();
    } catch (err) {
      showMessage(err.message, true);
    } finally {
      submitButton.disabled = false;
      submitButton.textContent = 'Submit';
    }
  });

  addButton.addEventListener('click', () => openForm(null));
  document.getElementById('story-cancel').addEventListener('click', closeForm);

  async function start() {
    if (!token) return;
    try {
      await loadMine();
      addButton.classList.remove('hidden');
      if (user && user.role === 'admin') await loadModeration();
    } catch (err) {
      showMessage(err.status === 401 ? 'Your session has expired. Sign in again to add a story.' : err.message, true);
    }
  }

  start();
})();