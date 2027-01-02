const test = require('node:test');
const assert = require('node:assert/strict');
const {
  tableRange,
  tableColumns,
  tableRows,
  formatTableNumber,
  tableCSV,
} = require('../public/js/calculator-table');

test('inclusive ranges use exact decimal steps, including across zero', () => {
  for (const [inputs, expected] of [
    [
      [-5, 5, 1],
      [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5],
    ],
    [
      [-4, -2, 1],
      [-4, -3, -2],
    ],
    [
      [-1, 1, 0.5],
      [-1, -0.5, 0, 0.5, 1],
    ],
    [[2, 2, 1], [2]],
    [
      ['0', '0.3', '0.1'],
      [0, 0.1, 0.2, 0.3],
    ],
    [
      [0, 1, 0.3],
      [0, 0.3, 0.6, 0.9],
    ],
    [
      [-1e308, 1e308, 1e308],
      [-1e308, 0, 1e308],
    ],
  ])
    assert.deepEqual(tableRange(inputs).xs, expected);
  assert.equal(tableRange([1, 500, 1]).xs.length, 500);
});

test('invalid or unrepresentable ranges return errors without partial data', () => {
  for (const inputs of [
    ['', 1, 1],
    [0, '', 1],
    [0, 1, ''],
    ['x', 1, 1],
    [0, Infinity, 1],
    [NaN, 1, 1],
    [0, 1, 0],
    [0, 1, -1],
    [1, 0, 1],
    [0, 500, 1],
    [0, 1, Number.MIN_VALUE],
    [1e16, 1e16 + 4, 1],
  ]) {
    const result = tableRange(inputs);
    assert.ok(result.error);
    assert.equal(result.xs, undefined);
  }
});

const equation = (exprs, fns) => ({ enabled: true, exprs, fns, color: 'red' });

test('only active branches contribute columns, in plot order', () => {
  const columns = tableColumns([
    equation(['x^2'], [(x) => x ** 2]),
    { enabled: false },
    equation([], []),
    equation(['2*x+1', '1/x'], [(x) => 2 * x + 1, (x) => 1 / x]),
  ]);
  assert.deepEqual(
    columns.map((c) => c.label),
    ['F1 · x^2', 'F4.1 · 2*x+1', 'F4.2 · 1/x'],
  );
  assert.deepEqual(tableRows([-2, 0, 2], columns), [
    [-2, 4, -3, -0.5],
    [0, 0, 1, null],
    [2, 4, 5, 0.5],
  ]);
});

test('domain errors, exceptions and unsupported results are isolated', () => {
  const functions = [
    Math.sqrt,
    Math.log,
    () => {
      throw Error();
    },
    () => ({}),
    () => -Infinity,
    (x) => x,
  ];
  assert.deepEqual(
    tableRows(
      [-1],
      functions.map((fn) => ({ fn })),
    ),
    [[-1, null, null, null, null, null, -1]],
  );
  assert.deepEqual([null, -0, 0.1 + 0.2, 1e-25].map(formatTableNumber), ['Undefined', '0', '0.3', '1e-25']);
});

test('CSV quotes labels, prefixes untrusted text and preserves numbers', () => {
  const columns = tableColumns([equation(['=a,"b"\n+1', '-x'], [(x) => 1 / x, (x) => -x])]);
  const rows = tableRows([-3, 0], columns);
  assert.equal(
    tableCSV(columns, rows),
    'x,"F1.1 · =a,""b""\n+1","F1.2 · -x"\r\n-3,-0.3333333333333333,3\r\n0,Undefined,0',
  );
  assert.equal(tableCSV(columns, []), '');
  assert.equal(tableCSV([], rows), '');
});

test('rejects precision loss before comparing endpoints or generating rows', () => {
  for (const [inputs, field] of [
    [['10000000000000000', '10000000000000001', '1'], 1],
    [['-9007199254740993', '0', '1e16'], 0],
    [['1e16', '1.0000000000000001e16', '1'], 1],
    [['0', '1', '0.10000000000000001'], 2],
    [['1e-400', '0', '1'], 0],
  ]) {
    const result = tableRange(inputs);
    assert.equal(result.field, field);
    assert.match(result.error, /precision/);
    assert.equal(result.xs, undefined);
  }
  assert.match(tableRange(['1e16', '10000000000000004', '1']).error, /too small/);
});

test('equivalent decimal and scientific spellings preserve valid endpoints and row limits', () => {
  assert.deepEqual(tableRange(['-01.000E-2', '.0100', '5e-3']).xs, [-0.01, -0.005, 0, 0.005, 0.01]);
  assert.deepEqual(tableRange(['1e16', '10000000000000000', '1']).xs, [1e16]);
  assert.deepEqual(tableRange(['5e-324', '1e-323', '5e-324']).xs, [Number.MIN_VALUE, 1e-323]);
  assert.equal(tableRange(['0', '4.99', '1e-2']).xs.length, 500);
  assert.match(tableRange(['0', '5', '1e-2']).error, /500/);
});

test('display and CSV preserve distinct safe integers and full numeric CSV precision', () => {
  const { xs } = tableRange(['100000000000000', '100000000000001', '1']);
  assert.deepEqual(xs.map(formatTableNumber), ['100000000000000', '100000000000001']);
  for (const n of [
    Number.MAX_SAFE_INTEGER,
    -Number.MAX_SAFE_INTEGER,
    Number.MAX_VALUE,
    Number.MIN_VALUE,
    Math.PI,
  ]) {
    assert.equal(formatTableNumber(n), String(n));
  }
  const columns = tableColumns([equation(['x', '1/3'], [(x) => x, () => 1 / 3])]);
  assert.equal(
    tableCSV(columns, tableRows(xs, columns)).split('\r\n')[2],
    '100000000000001,100000000000001,0.3333333333333333',
  );
});

test('rejects rounded intermediate values even when each step advances', () => {
  for (const inputs of [
    ['10000000000000000', '10000000000000006', '3'],
    ['-10000000000000006', '-10000000000000000', '3'],
    ['1e16', '1.0000000000000006e16', '3e0'],
    ['9007199254740992', '9007199254740998', '3'],
  ]) {
    const result = tableRange(inputs);
    assert.equal(result.field, 2);
    assert.match(result.error, /precision/);
    assert.equal(result.xs, undefined);
  }
});

test('accepts representable intermediate values across scales', () => {
  assert.deepEqual(
    tableRange(['1e16', '10000000000000006', '2']).xs,
    [10000000000000000, 10000000000000002, 10000000000000004, 10000000000000006],
  );
  assert.deepEqual(tableRange(['-0.30', '3e-1', '0.100']).xs, [-0.3, -0.2, -0.1, 0, 0.1, 0.2, 0.3]);
  assert.deepEqual(
    tableRange(['9007199254740990', '9007199254740992', '1']).xs,
    [9007199254740990, 9007199254740991, 9007199254740992],
  );
});
