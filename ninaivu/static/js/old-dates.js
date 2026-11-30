/**
 * The Dates tab — dates for photographs whose only date is the day they were
 * copied (features/old_dates).
 *
 * A look proposes and changes nothing. Each card shows the date Ninaivu
 * worked out, how sure it is and why, beside the date the photograph has
 * now; Accept, Turn down and Undo act on that one card. Only the index ever
 * changes: the file and its folder stay where they are.
 */

import { reportUnauthorized } from './api.js';
import * as i18n from './i18n.js';

const $ = (sel) => document.querySelector(sel);
const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

async function json(url, options = {}) {
  const response = await fetch(url, {
    headers: {
      Accept: 'application/json',
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
    },
    ...options,
  });
  if (response.status === 401) reportUnauthorized();
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(i18n.fromServer(data, i18n.t('Request failed ({status})', { status: response.status })));
  return data;
}

const post = (url, body = {}) => json(url, { method: 'POST', body: JSON.stringify(body) });

/** "about 1987", "the 1980s", "May 2007" or the day, as precise as it is. */
export function dateWords(key, precision) {
  if (!key) return i18n.t('no date');
  const [year, month] = key.split('-').map(Number);
  if (precision === 'decade') return i18n.t('the {decade}s', { decade: year - 5 });
  if (precision === 'year') return i18n.t('about {year}', { year });
  if (precision === 'month') {
    const when = new Date(year, month - 1, 1);
    return when.toLocaleDateString(i18n.locale?.() || undefined, { month: 'long', year: 'numeric' });
  }
  return key;
}

const STAGES = {
  starting: i18n.key('Starting…'),
  reading: i18n.key('Reading the library…'),
  'reading again': i18n.key('Reading dates inside the files again…'),
  'names and numbers': i18n.key('Comparing names, numbers and copies…'),
  faces: i18n.key('Comparing the people in them…'),
  looks: i18n.key('Comparing how they look…'),
};

const PAGE = 60;

export class OldDatesPanel {
  constructor({ toast } = {}) {
    this.toast = toast || (() => {});
    this.visible = false;
    this.timer = null;
    this.state = 'waiting';
    this.items = [];
    this.total = 0;
    this.last = null;
  }

  wire() {
    $('#od-look')?.addEventListener('click', () => this.look());
    $('#od-again')?.addEventListener('click', () => this.again());
    $('#od-accept-sure')?.addEventListener('click', () => this.acceptSure());
    $('#od-undo-all')?.addEventListener('click', () => this.undoAll());
    $('#od-more')?.addEventListener('click', () => this.load(true));
    document.querySelectorAll('.od-state').forEach((button) => {
      button.addEventListener('click', () => {
        this.state = button.dataset.state;
        document.querySelectorAll('.od-state').forEach((b) => b.classList.toggle('active', b === button));
        this.load();
      });
    });
    i18n.onChange(() => { if (this.last) { this.renderStatus(); this.renderGrid(); } });
  }

  show() { this.visible = true; this.load(); }

  hide() {
    this.visible = false;
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
  }

  async load(more = false) {
    const offset = more ? this.items.length : 0;
    try {
      const data = await json(`/api/old-dates?state=${encodeURIComponent(this.state)}&limit=${PAGE}&offset=${offset}`);
      this.last = data;
      this.items = more ? this.items.concat(data.items) : data.items;
      this.total = data.total;
      this.renderStatus();
      this.renderGrid();
      this.poll(data.progress?.running);
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }

  poll(running) {
    if (this.timer) { clearTimeout(this.timer); this.timer = null; }
    if (running && this.visible) this.timer = setTimeout(() => this.load(), 2000);
  }

  renderStatus() {
    const box = $('#od-status');
    if (!box || !this.last) return;
    box.replaceChildren();
    const progress = this.last.progress || {};
    const look = $('#od-look');
    if (progress.running) {
      const stage = STAGES[progress.stage] ? i18n.t(STAGES[progress.stage]) : progress.stage;
      const counted = progress.max ? ` ${progress.value} / ${progress.max}` : '';
      box.appendChild(el('p', 'hint', stage + counted));
      if (look) look.textContent = i18n.t('Stop');
    } else {
      if (look) look.textContent = i18n.t('Look for dates');
      const s = progress.summary || {};
      if (s.looked_at != null) {
        box.appendChild(el('p', 'hint', i18n.t(
          'Looked at {looked} photographs with no camera date: read {read} dates inside the files, and found a better date for {found}.',
          { looked: s.looked_at, read: s.read_again, found: s.found })));
      }
      if (progress.error) box.appendChild(el('p', 'warn', progress.error));
    }
    const counts = this.last.counts || {};
    const line = i18n.t('{waiting} waiting · {accepted} accepted · {declined} turned down', {
      waiting: counts.waiting || 0, accepted: counts.accepted || 0, declined: counts.declined || 0,
    });
    const count = $('#od-count');
    if (count) count.textContent = line;
    const tab = document.querySelector('#tabs [data-tab="old-dates"] .tab-count');
    if (tab) { tab.textContent = counts.waiting || ''; tab.hidden = !counts.waiting; }
    const sure = $('#od-accept-sure');
    if (sure) sure.hidden = this.state !== 'waiting' || !counts.waiting;
    const undo = $('#od-undo-all');
    if (undo) undo.hidden = this.state !== 'accepted' || !counts.accepted;
  }

  renderGrid() {
    const grid = $('#od-grid');
    if (!grid) return;
    grid.replaceChildren();
    if (!this.items.length) {
      grid.appendChild(el('p', 'hint', this.state === 'waiting'
        ? i18n.t('Nothing waiting. Press Look for dates to look at the photographs with no camera date.')
        : i18n.t('Nothing here.')));
    }
    for (const item of this.items) grid.appendChild(this.card(item));
    const more = $('#od-more');
    if (more) more.hidden = this.items.length >= this.total;
  }

  card(item) {
    const card = el('div', 'st-card chosen od-card');
    const shot = el('div', 'st-shot');
    const img = el('img');
    img.loading = 'lazy';
    img.alt = item.filename;
    img.src = `${item.thumb}&v=${encodeURIComponent(item.thumb_v || '')}`;
    shot.appendChild(img);
    card.appendChild(shot);
    const meta = el('div', 'st-meta');
    meta.appendChild(el('span', 'st-name', item.filename));
    meta.appendChild(el('strong', 'od-date', dateWords(item.date, item.precision)));
    meta.appendChild(el('span', 'st-conf', i18n.t('{percent}% sure · now {date}', {
      percent: Math.round(item.confidence * 100),
      date: this.state === 'accepted' ? (item.was || i18n.t('no date')) : (item.now || i18n.t('no date')),
    })));
    const why = el('ul', 'od-why');
    for (const reason of item.reasons || []) {
      why.appendChild(el('li', null, i18n.t(reason.text, reason.args || {})));
    }
    meta.appendChild(why);
    card.appendChild(meta);
    const row = el('div', 'row od-actions');
    if (this.state === 'waiting') {
      row.appendChild(this.button(i18n.t('Accept'), 'btn primary', () => this.act('accept', item)));
      row.appendChild(this.button(i18n.t('Turn down'), 'btn ghost', () => this.act('decline', item)));
    } else if (this.state === 'accepted') {
      row.appendChild(this.button(i18n.t('Undo'), 'btn ghost', () => this.act('undo', item)));
    }
    card.appendChild(row);
    return card;
  }

  button(label, className, onClick) {
    const button = el('button', className, label);
    button.type = 'button';
    button.addEventListener('click', onClick);
    return button;
  }

  async act(what, item) {
    try {
      await post(`/api/old-dates/${what}`, { ids: [item.id] });
      this.items = this.items.filter((i) => i.id !== item.id);
      this.total -= 1;
      await this.load();
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }

  async look() {
    try {
      if (this.last?.progress?.running) await post('/api/old-dates/stop');
      else await post('/api/old-dates/look');
      await this.load();
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }

  async acceptSure() {
    try {
      const done = await post('/api/old-dates/accept', { min_confidence: 0.8 });
      this.toast(i18n.t('{count} photographs moved to their dates.', { count: done.accepted }));
      await this.load();
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }

  async undoAll() {
    try {
      const done = await post('/api/old-dates/undo', {});
      this.toast(i18n.t('{count} photographs put back at the dates they had.', { count: done.undone }));
      await this.load();
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }

  async again() {
    try {
      const done = await post('/api/old-dates/again');
      this.toast(i18n.t('{count} turned-down dates offered again.', { count: done.again }));
      await this.load();
    } catch (exc) {
      this.toast(exc.message, true);
    }
  }
}
