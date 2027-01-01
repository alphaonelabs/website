import assert from 'node:assert/strict';
import test, { beforeEach } from 'node:test';
import StateManager from '../js/modules/StateManager.js';

beforeEach(() => {
    const values = new Map();
    globalThis.localStorage = {
        getItem: (key) => values.get(key) ?? null,
        setItem: (key, value) => values.set(key, value)
    };
});

function setup() {
    const state = new StateManager();
    for (const type of ['frame', 'button', 'text']) {
        state.addElement(type);
    }
    return state;
}

function layerOrder(state) {
    return [...state.getCurrentPage().elements]
        .sort((a, b) => a.zIndex - b.zIndex)
        .map(element => element.type);
}

test('sending the top layer back puts it below the element at z-index zero', () => {
    const state = setup();
    state.sendToBack('3');
    assert.deepEqual(layerOrder(state), ['text', 'frame', 'button']);
    assert.equal(state.getCurrentPage().elements.find(x => x.id === '3').zIndex, 0);
});

test('sending a middle layer back preserves the order of the other layers', () => {
    const state = setup();
    state.sendToBack('2');
    assert.deepEqual(layerOrder(state), ['button', 'frame', 'text']);
});

test('undo and redo restore the visual layer order', () => {
    const state = setup();
    state.sendToBack('3');
    state.undo();
    assert.deepEqual(layerOrder(state), ['frame', 'button', 'text']);
    state.redo();
    assert.deepEqual(layerOrder(state), ['text', 'frame', 'button']);
});

test('sending an already bottom layer back preserves the order', () => {
    const state = setup();
    state.sendToBack('1');
    assert.deepEqual(layerOrder(state), ['frame', 'button', 'text']);
});
