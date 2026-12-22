'use strict';

(() => {
  const learnOrigin = 'https://learn.alphaonelabs.com';
  const status = document.getElementById('embedStatus');
  const query = new URLSearchParams(window.location.search);
  const domain = query.get('domain') || '';
  const experiment = query.get('experiment') || '';
  const version = 1;
  let connected = false;

  function reply(type, details = {}) {
    window.parent.postMessage({ type, version, domain, experiment, ...details }, learnOrigin);
  }

  async function loadExperiment() {
    if (!['physics', 'chemistry', 'biology'].includes(domain) || !/^[a-z0-9_-]{1,64}$/.test(experiment)) {
      throw new Error('This experiment link is incomplete or invalid.');
    }

    const response = await fetch('/api/experiments/' + domain + '/' + experiment);
    if (!response.ok) throw new Error('This experiment could not be loaded.');
    const selected = await response.json();
    if (selected.id !== experiment) throw new Error('This experiment could not be loaded.');

    state.domain = domain;
    selectExperiment(selected);
    status.hidden = true;
    return true;
  }

  const loaded = loadExperiment().catch((error) => {
    status.textContent = error instanceof TypeError
      ? 'QuantaLab is unavailable. Please try again.'
      : 'This experiment could not be opened. Check the link or try again.';
    return false;
  });

  window.addEventListener('message', async (event) => {
    if (window.parent === window || event.source !== window.parent || event.origin !== learnOrigin) return;
    const message = event.data;
    if (!message || message.version !== version) return;

    if (message.type === 'quantalab:connect') {
      const ready = await loaded;
      if (!ready) {
        reply('quantalab:error');
        return;
      }
      if (!connected && message.params && typeof message.params === 'object' && !Array.isArray(message.params)) {
        applyExperimentParameters(message.params);
      }
      connected = true;
      reply('quantalab:ready');
    } else if (message.type === 'quantalab:capture' && connected && Number.isSafeInteger(message.requestId)) {
      reply('quantalab:state', { requestId: message.requestId, params: { ...state.params } });
    }
  });
})();
