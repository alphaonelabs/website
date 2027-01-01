import assert from 'node:assert/strict';
import test from 'node:test';
import StateManager from '../js/modules/StateManager.js';

const pages = [
    { id: 'page-a', name: 'Page A', elements: [] },
    { id: 'page-b', name: 'Page B', elements: [] },
];

for (const [currentPageId, expected] of [['removed', 'page-a'], ['page-b', 'page-b']]) {
    test(`restores ${expected} from saved project with active page ${currentPageId}`, () => {
        globalThis.localStorage = { getItem: () => JSON.stringify({ pages, currentPageId }) };
        const state = new StateManager();
        assert.equal(state.getCurrentPage().id, expected);
    });

    test(`restores ${expected} from imported project with active page ${currentPageId}`, () => {
        globalThis.localStorage = { getItem: () => null, setItem: () => {} };
        const state = new StateManager();
        assert.equal(state.importFromJSON(JSON.stringify({ pages, currentPageId })), true);
        assert.equal(state.getCurrentPage().id, expected);
        state.addElement('button');
        assert.equal(state.getCurrentPage().elements.length, 1);
    });
}
