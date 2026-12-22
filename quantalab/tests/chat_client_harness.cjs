const fs = require('node:fs');
const vm = require('node:vm');

// Execute the real client; only its DOM and network environment are doubled.
class Element {
  constructor() {
    this.classList = {add() {}, remove() {}, toggle() {}};
    this.style = {};
    this.dataset = {};
    this.value = '';
  }
  getContext() { return {clearRect() {}}; }
  setAttribute() {}
  addEventListener() {}
  appendChild() {}
  remove() {}
}
const requests = [];
const media = () => ({matches: true, addEventListener() {}});
const context = vm.createContext({
  document: {
    querySelector: () => new Element(),
    querySelectorAll: () => [],
    documentElement: {},
    createElement: () => new Element(),
    addEventListener() {},
  },
  window: {matchMedia: media},
  matchMedia: media,
  MutationObserver: class { observe() {} },
  getComputedStyle: () => ({getPropertyValue: () => ''}),
  requestAnimationFrame: () => 0,
  cancelAnimationFrame() {},
  setTimeout: () => 0,
  clearTimeout() {},
  fetch: async (url, options) => {
    if (url === '/api/mentor') {
      requests.push(JSON.parse(options.body));
      return {ok: true, json: async () => ({response: 'A hint.'})};
    }
    return {ok: true, json: async () => ({experiments: []})};
  },
  console,
});
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);
(async () => {
  for (const question of JSON.parse(process.argv[3])) {
    context.question = question;
    await vm.runInContext('sendMessage(question)', context);
  }
  process.stdout.write(JSON.stringify(requests));
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
