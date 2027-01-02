/**
 * Session times. They are stored in UTC as "YYYY-MM-DD HH:MMZ" and shown in the viewer's timezone.
 * Older rows have no timezone ("legacy"): we cannot know which one was meant, so they are shown as stored.
 */
const SessionTime = (() => {
  const STORED = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)(?:\.\d+)?(Z|[+-]\d{2}:\d{2})?$/;
  const DISPLAY = { year: 'numeric', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' };
  const pad = (n, width = 2) => String(n).padStart(width, '0');

  function hasZone(value) {
    const match = STORED.exec(value || '');
    return Boolean(match && match[3]);
  }

  /** Stored value -> Date, or null. A legacy value is read in the viewer's timezone. */
  function parse(value) {
    if (!value) return null;
    // Safari can reject a space between the date and the time.
    const date = new Date(String(value).replace(/^(\d{4}-\d{2}-\d{2}) /, '$1T'));
    return isNaN(date.getTime()) ? null : date;
  }

  function parseCalendar(value) {
    const match = STORED.exec(value || '');
    if (!match) return null;
    const date = parse(match[3] ? value : value + 'Z');
    if (!match[3] && date && date.toISOString().slice(0, 10) !== match[1]) return null;
    return date;
  }

  function isLegacy(value) {
    return Boolean(value) && !hasZone(value);
  }

  /** datetime-local value -> "YYYY-MM-DD HH:MMZ". */
  function toUtc(local) {
    const match = STORED.exec(local || '');
    const date = match && parse(local);
    if (date && !match[3]) {
      // Date silently advances nonexistent local times through the spring DST gap.
      const entered = match[1] + 'T' + match[2].slice(0, 5);
      if (localMinutes(date) !== entered) return null;
    }
    // Pass an invalid value on, so the server rejects it instead of saving no time.
    return date ? date.toISOString().slice(0, 16).replace('T', ' ') + 'Z' : (local || '');
  }

  /** Stored value -> datetime-local value: UTC in the viewer's timezone, legacy as stored. */
  function toLocalInput(value) {
    const match = STORED.exec(value || '');
    if (!match) return '';
    if (!match[3]) return match[1] + 'T' + match[2];
    const date = parse(value);
    if (!date) return '';
    return localMinutes(date);
  }

  function localMinutes(date) {
    return pad(date.getFullYear(), 4) + '-' + pad(date.getMonth() + 1) + '-' + pad(date.getDate()) +
      'T' + pad(date.getHours()) + ':' + pad(date.getMinutes());
  }

  /** Start and end as plain text. Escape it before putting it into HTML. */
  function format(start, end) {
    const formatter = new Intl.DateTimeFormat(undefined, DISPLAY);
    const from = hasZone(start) && parse(start);
    const to = hasZone(end) && parse(end);
    if (from && to && from < to && formatter.formatRange && from.getTimezoneOffset() === to.getTimezoneOffset()) {
      return formatter.formatRange(from, to);
    }

    const note = ' (time zone not set)';
    const one = (value, date) => (date ? formatter.format(date) : value + note);
    if (start && end && !from && !to) return start + ' – ' + end + note;
    return [start && one(start, from), end && one(end, to)].filter(Boolean).join(' – ');
  }

  function zoneName() {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || 'local time';
    return zone === 'Asia/Calcutta' ? 'Asia/Kolkata' : zone; // Chrome reports India by its old name
  }

  return { parse, parseCalendar, isLegacy, toUtc, toLocalInput, format, zoneName };
})();
