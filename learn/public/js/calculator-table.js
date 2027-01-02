'use strict';

// Compare decimal spellings without rounding the input or expanding large exponents.
function decimalParts(input) {
  const [mantissa, exponent = '0'] = String(input).trim().toLowerCase().split('e');
  const [whole, fraction = ''] = mantissa.replace(/^[+-]/, '').split('.');
  const digits = (whole + fraction).replace(/^0+/, '');
  if (!digits) return { digits: '0', power: 0 };
  let length = digits.length;
  while (digits[length - 1] === '0') length--;
  const significant = digits.slice(0, length);
  const power = Number(exponent) - fraction.length + digits.length - significant.length;
  return { digits: significant, power };
}

function preservesDecimal(input, converted) {
  const { digits, power } = decimalParts(input);
  return digits === converted.digits && power === converted.power;
}

function tableRange(inputs) {
  const values = inputs.map((value) => (String(value).trim() === '' ? NaN : Number(value)));
  const invalid = values.findIndex((value) => !Number.isFinite(value));
  if (invalid !== -1) return { field: invalid, error: 'Enter a valid number.' };

  const parts = values.map(decimalParts);
  const imprecise = inputs.findIndex((input, i) => !preservesDecimal(input, parts[i]));
  if (imprecise !== -1) {
    return {
      field: imprecise,
      error: 'This number exceeds the graph’s precision. Use fewer significant digits.',
    };
  }

  const [start, end, step] = values;
  if (step <= 0) return { field: 2, error: 'Step size must be greater than zero.' };
  if (start > end) return { field: 0, error: 'Start must be less than or equal to end.' };
  if (start === end) return { xs: [start] };

  // Scale only the validated, bounded decimal parts to a shared unit.
  const unit = Math.min(...parts.map((part) => part.power));
  const [first, last, stride] = parts.map(({ digits, power }, i) => {
    const integer = BigInt(digits) * 10n ** BigInt(power - unit);
    return values[i] < 0 ? -integer : integer;
  });
  const count = (last - first) / stride + 1n;
  if (count > 500n) {
    return { field: 2, error: 'This range exceeds 500 rows. Increase the step or reduce the range.' };
  }
  const xs = [];
  for (let i = 0n; i < count; i++) {
    const exact = `${first + i * stride}e${unit}`;
    const x = Number(exact);
    if (x <= xs.at(-1)) return { field: 2, error: 'Step is too small at this magnitude.' };
    if (!preservesDecimal(exact, decimalParts(x))) {
      return {
        field: 2,
        error: 'The graph cannot preserve this step with enough precision. Try another step.',
      };
    }
    xs.push(x);
  }
  return { xs };
}

function tableColumns(equations) {
  return equations.flatMap((eq, index) =>
    !eq.enabled
      ? []
      : eq.fns.map((fn, branch) => {
          const number = eq.fns.length > 1 ? `${index + 1}.${branch + 1}` : index + 1;
          return { fn, color: eq.color, label: `F${number} · ${eq.exprs[branch]}` };
        }),
  );
}

function tableRows(xs, columns) {
  return xs.map((x) => [
    x,
    ...columns.map(({ fn }) => {
      try {
        const y = fn(x);
        return Number.isFinite(y) ? y : null;
      } catch {
        return null;
      }
    }),
  ]);
}

function formatTableNumber(value) {
  if (value === null) return 'Undefined';
  if (Number.isInteger(value)) return String(value);
  // Only shorten decimals when the discarded tail is within floating-point noise.
  const rounded = Number(value.toPrecision(15));
  return String(Math.abs(value - rounded) <= Math.abs(value) * Number.EPSILON ? rounded : value);
}

function tableCSV(columns, rows) {
  if (!columns.length || !rows.length) return '';
  // Each label starts with a trusted function number, before any user input.
  const headers = columns.map(({ label }) => `"${label.replaceAll('"', '""')}"`);
  return [
    ['x', ...headers].join(','),
    ...rows.map((row) => row.map((value) => value ?? 'Undefined').join(',')),
  ].join('\r\n');
}

if (typeof module !== 'undefined')
  module.exports = { tableRange, tableColumns, tableRows, formatTableNumber, tableCSV };
