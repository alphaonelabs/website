'use strict';

(() => {
  const origin = 'https://quantalab.alphaonelabs.com';
  const version = 1;
  const responseTimeout = 12000;
  const select = document.getElementById('practice-experiment');
  const save = document.getElementById('practice-save');
  const retry = document.getElementById('practice-retry');
  const open = document.getElementById('practice-open');
  const status = document.getElementById('practice-status');
  const container = document.getElementById('practice-frame');

  let lab;
  let frame;
  let ready = false;
  let loadTimer;
  let captureTimer;
  let requestNumber = 0;
  let pendingCapture = null;

  function validParameters(params) {
    if (!params || typeof params !== 'object' || Array.isArray(params)) return false;
    const entries = Object.entries(params);
    return entries.length > 0 && entries.length <= 20 &&
      entries.every(([key, value]) => /^[a-z0-9_-]{1,64}$/.test(key) && Number.isFinite(value));
  }

  function settingsKey() {
    return 'learn:quantalab:v1:' + lab.domain + ':' + lab.experiment;
  }

  function loadSettings() {
    try {
      const json = localStorage.getItem(settingsKey());
      const params = json && json.length < 4096 ? JSON.parse(json) : null;
      return validParameters(params) ? params : null;
    } catch {
      return null;
    }
  }

  function send(type, details = {}) {
    frame.contentWindow.postMessage({ type, version, ...details }, origin);
  }

  function showLoadError() {
    status.textContent = 'The experiment could not be loaded. Retry or open it in QuantaLab.';
    retry.hidden = false;
  }

  function showExperiment() {
    clearTimeout(loadTimer);
    clearTimeout(captureTimer);
    pendingCapture = null;
    ready = false;
    save.disabled = true;
    retry.hidden = true;
    status.textContent = 'Loading experiment...';

    const option = select.selectedOptions[0];
    lab = { domain: option.dataset.domain, experiment: option.value };
    const src = new URL('/embed', origin);
    src.search = new URLSearchParams(lab);
    open.href = src.href;

    const nextFrame = document.createElement('iframe');
    nextFrame.title = option.textContent.trim() + ' experiment';
    nextFrame.className = 'block w-full border-0';
    nextFrame.style.height = 'min(52rem, max(32rem, 80vh))';
    nextFrame.setAttribute('sandbox', 'allow-scripts allow-same-origin');
    nextFrame.referrerPolicy = 'no-referrer';
    nextFrame.addEventListener('load', () => {
      if (frame !== nextFrame) return;
      send('quantalab:connect', { params: loadSettings() });
    });

    frame = nextFrame;
    frame.src = src.href;
    container.replaceChildren(frame);
    loadTimer = setTimeout(showLoadError, responseTimeout);
  }

  window.addEventListener('message', (event) => {
    if (!frame || event.source !== frame.contentWindow || event.origin !== origin) return;
    const data = event.data;
    if (!data || data.version !== version || data.domain !== lab.domain || data.experiment !== lab.experiment) return;

    if (data.type === 'quantalab:ready') {
      clearTimeout(loadTimer);
      ready = true;
      save.disabled = pendingCapture !== null;
      retry.hidden = true;
      status.textContent = loadSettings() ? 'Experiment ready. Saved settings loaded.' : 'Experiment ready.';
    } else if (data.type === 'quantalab:error' && !ready) {
      clearTimeout(loadTimer);
      showLoadError();
    } else if (data.type === 'quantalab:state' && pendingCapture !== null && data.requestId === pendingCapture) {
      clearTimeout(captureTimer);
      pendingCapture = null;
      save.disabled = false;
      try {
        if (!validParameters(data.params)) throw new Error('Invalid settings');
        localStorage.setItem(settingsKey(), JSON.stringify(data.params));
        status.textContent = 'Settings saved in this browser.';
      } catch {
        status.textContent = 'Settings could not be saved in this browser.';
      }
    }
  });

  save.addEventListener('click', () => {
    if (!ready || pendingCapture !== null) return;
    pendingCapture = ++requestNumber;
    save.disabled = true;
    status.textContent = 'Saving settings...';
    send('quantalab:capture', { requestId: pendingCapture });
    captureTimer = setTimeout(() => {
      pendingCapture = null;
      save.disabled = false;
      status.textContent = 'The experiment did not respond. Try saving again.';
    }, responseTimeout);
  });

  select.addEventListener('change', () => {
    const page = new URL(window.location.href);
    page.searchParams.set('experiment', select.value);
    history.replaceState(null, '', page);
    showExperiment();
  });
  retry.addEventListener('click', showExperiment);

  const initial = new URLSearchParams(window.location.search).get('experiment');
  if ([...select.options].some((option) => option.value === initial)) select.value = initial;
  showExperiment();
})();
