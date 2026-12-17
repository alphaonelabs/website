import assert from 'node:assert/strict';
import { test } from 'node:test';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../js/modules/StateManager.js', import.meta.url), 'utf8');

function createState() {
    const StateManager = runInNewContext(source.replace('export default StateManager;', 'StateManager;'), {
        localStorage: { getItem: () => null, setItem: () => {} }
    });
    return new StateManager();
}

for (const [label, add] of [
    ['toolbar', (state) => state.addElement('button')],
    ['canvas drop', (state) => state.addElementAtPosition('button', 150, 150)]
]) {
    test(`a new element added by ${label} goes above existing layers`, () => {
        const state = createState();
        add(state);
        add(state);
        const [front, removed] = state.getCurrentPage().elements;
        state.bringToFront(front.id);
        state.deleteElement(removed.id);

        add(state);
        const [existing, added] = state.getCurrentPage().elements;
        assert.ok(added.zIndex > existing.zIndex,
            `new layer ${added.zIndex} should be above existing layer ${existing.zIndex}`);
    });

    test(`a new element added by ${label} uses valid indices from imported projects`, () => {
        const state = createState();
        state.importFromJSON(JSON.stringify({
            pages: [{
                id: '1',
                elements: [
                    { id: '1', zIndex: 2 },
                    { id: '2', zIndex: '7' },
                    { id: '3' },
                    { id: '4', zIndex: 'invalid' }
                ]
            }],
            currentPageId: '1',
            nextElementId: 5
        }));

        add(state);
        assert.equal(state.getCurrentPage().elements.at(-1).zIndex, 8);
    });

    test(`a new element added by ${label} gets an integer above fractional layers`, () => {
        const state = createState();
        state.importFromJSON(JSON.stringify({
            pages: [{
                id: '1',
                elements: [
                    { id: '1', zIndex: 2 },
                    { id: '2', zIndex: 2.5 }
                ]
            }],
            currentPageId: '1',
            nextElementId: 3
        }));

        add(state);
        assert.equal(state.getCurrentPage().elements.at(-1).zIndex, 3);
    });
}
