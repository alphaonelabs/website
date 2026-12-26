const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const chromeSource = fs.readFileSync(path.join(__dirname, "..", "chrome.js"), "utf8");

function createHeader() {
  let activeElement = null;
  const documentListeners = {};
  const headerFocusTargets = new Set();
  const attributes = new Map();
  const burgerListeners = {};
  const header = {
    classList: {
      open: false,
      toggle(_name, force) {
        this.open = force;
      },
      contains() {
        return this.open;
      },
    },
    contains(element) {
      return headerFocusTargets.has(element);
    },
  };
  const burger = {
    visible: true,
    getClientRects() {
      return this.visible ? [{}] : [];
    },
    focus() {
      activeElement = this;
    },
    setAttribute(name, value) {
      attributes.set(name, value);
    },
    addEventListener(name, listener) {
      burgerListeners[name] = listener;
    },
  };
  const drawerLink = {
    focus() {
      activeElement = this;
    },
  };
  const drawer = { querySelector: () => drawerLink };
  const details = {
    open: false,
    contains: (element) => element === summary || element === sitesLink,
  };
  const summary = { focus() { activeElement = this; } };
  const sitesLink = {};
  const brand = { focus() { activeElement = this; } };
  headerFocusTargets.add(burger);
  headerFocusTargets.add(drawerLink);

  const root = {
    innerHTML: "",
    querySelector(selector) {
      return {
        ".toggle": null,
        header,
        ".mobile": burger,
        ".brand": brand,
        ".drawer": drawer,
        details,
        "details summary": summary,
      }[selector];
    },
    get activeElement() {
      return activeElement;
    },
  };
  const host = {
    shadowRoot: null,
    attachShadow() {
      this.shadowRoot = root;
      return root;
    },
    getAttribute: () => null,
    hasAttribute: () => false,
    setAttribute(name, value) {
      attributes.set(name, value);
    },
  };
  const html = {
    getAttribute: () => null,
    setAttribute() {},
  };
  const customElements = new Map();
  const context = {
    HTMLElement: class {},
    CustomEvent: class {},
    customElements: {
      get: (name) => customElements.get(name),
      define: (name, value) => customElements.set(name, value),
    },
    document: {
      documentElement: html,
      cookie: "",
      addEventListener(name, listener) {
        documentListeners[name] = listener;
      },
      dispatchEvent() {},
    },
    location: { hostname: "localhost" },
    matchMedia: () => ({ matches: false, addEventListener() {} }),
    window: {},
  };
  vm.runInNewContext(chromeSource, context, { filename: "chrome.js" });
  const instance = new (customElements.get("a1-header"))();
  Object.assign(instance, host);
  instance.connectedCallback();

  return {
    attributes,
    brand,
    burger,
    burgerListeners,
    drawerLink,
    documentListeners,
    details,
    header,
    sitesLink,
    summary,
    getActiveElement: () => activeElement,
    setActiveElement(element) {
      activeElement = element;
    },
  };
}

test("Escape closes the drawer and returns focus to the toggle from inside the header", () => {
  const { attributes, burger, burgerListeners, documentListeners, drawerLink, getActiveElement, header } = createHeader();
  burgerListeners.click();
  assert.equal(header.classList.open, true);
  assert.equal(getActiveElement(), drawerLink);

  let prevented = false;
  documentListeners.keydown({ key: "Escape", preventDefault: () => { prevented = true; } });

  assert.equal(header.classList.open, false);
  assert.equal(attributes.get("aria-expanded"), "false");
  assert.equal(attributes.get("aria-label"), "Open menu");
  assert.equal(getActiveElement(), burger);
  assert.equal(prevented, true);
});

test("Escape restores focus to the visible brand after widening the viewport", () => {
  const { brand, burger, burgerListeners, documentListeners, getActiveElement, header } = createHeader();
  burgerListeners.click();
  burger.visible = false;

  documentListeners.keydown({ key: "Escape", preventDefault() {} });

  assert.equal(header.classList.open, false);
  assert.equal(getActiveElement(), brand);
});

test("Escape closes Sites and restores focus to its summary", () => {
  const { details, documentListeners, sitesLink, summary, getActiveElement, setActiveElement } = createHeader();
  details.open = true;
  setActiveElement(sitesLink);
  let prevented = false;

  documentListeners.keydown({ key: "Escape", preventDefault: () => { prevented = true; } });

  assert.equal(details.open, false);
  assert.equal(getActiveElement(), summary);
  assert.equal(prevented, true);
});

test("Escape from Sites also closes an open mobile drawer", () => {
  const { attributes, burgerListeners, details, documentListeners, header, sitesLink, summary, getActiveElement, setActiveElement } = createHeader();
  burgerListeners.click();
  details.open = true;
  setActiveElement(sitesLink);

  documentListeners.keydown({ key: "Escape", preventDefault() {} });

  assert.equal(details.open, false);
  assert.equal(header.classList.open, false);
  assert.equal(attributes.get("aria-expanded"), "false");
  assert.equal(getActiveElement(), summary);
});

test("Clicking outside closes Sites and the mobile drawer", () => {
  const { attributes, burgerListeners, details, documentListeners, header } = createHeader();
  burgerListeners.click();
  details.open = true;

  documentListeners.click({ composedPath: () => [{}] });

  assert.equal(details.open, false);
  assert.equal(header.classList.open, false);
  assert.equal(attributes.get("aria-expanded"), "false");
});

test("Escape closes the drawer without moving focus or preventing default outside the header", () => {
  const { attributes, burgerListeners, documentListeners, getActiveElement, header, setActiveElement } = createHeader();
  const outsideControl = {};
  burgerListeners.click();
  setActiveElement(outsideControl);

  let prevented = false;
  documentListeners.keydown({ key: "Escape", preventDefault: () => { prevented = true; } });

  assert.equal(header.classList.open, false);
  assert.equal(attributes.get("aria-expanded"), "false");
  assert.equal(attributes.get("aria-label"), "Open menu");
  assert.equal(getActiveElement(), outsideControl);
  assert.equal(prevented, false);
});
