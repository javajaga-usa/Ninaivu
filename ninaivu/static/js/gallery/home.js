/** Home is a presentation of this profile's gallery response. No separate
 * feed, persisted media IDs or requests for original files. */
import { thumbUrl } from '../api.js';
import * as i18n from '../i18n.js';
import { state, store } from '../store.js';
import { $ } from '../ui.js';

let openPhotos;
let recent = [];
const pinsKey = () => 'pinnedAlbums.' + state.user?.id;
const panel = () => $('#family-home');
const startupKey = () => 'home.' + state.user?.id;

function picture(item, size) {
  const img = document.createElement('img');
  img.alt = '';
  img.decoding = 'async';
  if (size <= 320) img.loading = 'lazy';
  img.src = thumbUrl(item.id, size, item.v);
  return img;
}

function dateLabel(key) {
  const date = new Date(key + 'T00:00:00');
  if (Number.isNaN(date.getTime())) return i18n.t('Memories');
  return date.toLocaleDateString(i18n.locale(), { month: 'long', day: 'numeric', year: 'numeric' });
}

function card(item, title, subtitle, select) {
  const button = document.createElement('button');
  button.className = 'home-card';
  const cover = document.createElement('span');
  if (item.id) cover.append(picture(item, 320));
  else cover.textContent = title.slice(0, 1);
  const name = document.createElement('b');
  name.textContent = title;
  const detail = document.createElement('small');
  detail.textContent = subtitle;
  button.append(cover, name, detail);
  button.onclick = select;
  return button;
}

function row(selector, cards) {
  const section = $(selector);
  section.hidden = !cards.length;
  section.querySelector('.home-row').replaceChildren(...cards);
}

// The tuple is the same compact record the virtual grid consumes (layout.js).
export function highlights(segments) {
  const shots = [];
  for (const segment of segments) {
    for (const [id, aspect, kind, flags, , v, swatch] of segment.items) {
      if (kind !== 0 || !(flags & 2) || (flags & (4 | 128))) continue;
      shots.push({ id, aspect, v, swatch, day: segment.key });
      if (shots.length === 48) return shots;
    }
  }
  return shots;
}

function feature(shots, ids) {
  // Prefer wide covers from different days, then fill out short collections.
  const wide = shots.filter((shot) => shot.aspect >= 120);
  const pool = [...new Set([...wide, ...shots])];
  const days = new Set();
  const distinct = pool.filter(({ day }) => {
    if (days.has(day)) return false;
    days.add(day);
    return true;
  });
  const covers = [...new Set([...distinct, ...pool])].slice(0, 6);
  let index = Math.max(0, covers.findIndex((shot) => String(shot.id) === panel().dataset.cover));
  function draw(step) {
    index = (index + step + covers.length) % covers.length;
    const shot = covers[index];
    panel().dataset.cover = shot.id;
    const tone = /^[0-9a-f]{3}$/i.test(shot.swatch) ? '#' + shot.swatch : 'var(--accent)';
    panel().style.setProperty('--tone', tone);
    $('#home-art').replaceChildren(picture(shot, 640));
    $('#home-title').textContent = dateLabel(shot.day);
    $('#home-position').textContent = (index + 1) + ' / ' + covers.length;
    $('#home-play').onclick = () => openPhotos(ids, ids.indexOf(shot.id));
  }
  $('.home-switch').hidden = covers.length < 2;
  $('#home-prev').onclick = () => draw(-1);
  $('#home-next').onclick = () => draw(1);
  draw(0);
}

export const familyHome = {
  preferred() {
    return Boolean(state.user?.id && store.get(startupKey(), false));
  },
  reset() {
    recent = [];
    panel().hidden = true;
    $('#scroller').inert = false;
    delete panel().dataset.cover;
    panel().style.removeProperty('--tone');
    $('#home-art').replaceChildren();
    $('#home-title').textContent = '';
    $('#home-position').textContent = '';
    for (const id of ['home-play', 'home-prev', 'home-next']) $('#' + id).onclick = null;
    panel().querySelectorAll('.home-row').forEach((el) => el.replaceChildren());
  },
  sync(filtered) {
    if (state.view !== 'home' || filtered) this.reset();
    for (const button of document.querySelectorAll('#family-dock button')) {
      if (button.dataset.go === state.view && !filtered) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    }
  },
  show(segments, memories, resetScroll) {
    const shots = highlights(segments);
    if (!shots.length) { this.reset(); return; }
    recent = shots;
    const ids = shots.map((shot) => shot.id);
    panel().hidden = false;
    $('#scroller').inert = true;
    if (resetScroll) panel().scrollTop = 0;
    feature(shots, ids);
    this.albums(state.albums);
    this.memories(memories);
    row('#home-photos', shots.slice(0, 12).map((shot, index) =>
      card(shot, dateLabel(shot.day), '', () => openPhotos(ids, index))));
    $('#home-start').parentElement.hidden = !state.user?.id;
    $('#home-start').checked = this.preferred();
  },
  older(segments) {
    if (panel().hidden || !recent.length) return;
    const byId = new Map();
    const past = highlights(segments);
    recent.forEach((shot, index) => {
      byId.set(shot.id, shot);
      if (past[index]) byId.set(past[index].id, past[index]);
    });
    for (const shot of past) byId.set(shot.id, shot);
    feature([...byId.values()], [...byId.keys()]);
  },
  albums(albums) {
    if (panel().hidden) return;
    if (state.user?.role === 'guest') { row('#home-albums', []); return; }
    const pins = store.get(pinsKey(), []);
    const pinned = new Set(Array.isArray(pins) ? pins : []);
    const sorted = [...albums].sort((a, b) => Number(pinned.has(b.id)) - Number(pinned.has(a.id)));
    row('#home-albums', sorted.slice(0, 24).map((album) => {
      const tile = document.createElement('div');
      tile.className = 'home-album';
      const open = card({ id: album.cover_id }, album.name, i18n.items(album.n), () => {
        $('#album-list [data-album="' + Number(album.id) + '"]')?.click();
      });
      const pin = document.createElement('button');
      pin.className = 'home-pin';
      pin.dataset.pin = album.id;
      pin.setAttribute('aria-pressed', String(pinned.has(album.id)));
      pin.setAttribute('aria-label', i18n.t('Pin album') + ' · ' + album.name);
      pin.textContent = pinned.has(album.id) ? '★' : '☆';
      pin.onclick = () => {
        if (pinned.has(album.id)) pinned.delete(album.id);
        else pinned.add(album.id);
        store.set(pinsKey(), [...pinned]);
        this.albums(albums);
        $('#home-albums [data-pin="' + Number(album.id) + '"]')?.focus();
      };
      tile.append(open, pin);
      return tile;
    }));
  },
  memories(items) {
    if (panel().hidden) return;
    const ids = items.map((item) => item.id);
    row('#home-memories', items.slice(0, 12).map((item, index) =>
      card({ id: item.id, v: item.thumb_v }, dateLabel(item.date?.slice(0, 10)), item.city || '',
        () => openPhotos(ids, index))));
  },
};

export function wireFamilyHome(open) {
  openPhotos = open;
  $('#home-start').onchange = (event) => store.set(startupKey(), event.target.checked);
  document.querySelectorAll('[data-go]').forEach((button) => {
    button.onclick = () => {
      if (button.dataset.go === 'search') {
        $('#search').focus();
        return;
      }
      if (button.dataset.go === 'more') {
        $('#sidebar-toggle').click();
        return;
      }
      if (button.dataset.go === 'albums') {
        if (!$('.shell').classList.contains('mobile-open')) $('#sidebar-toggle').click();
        $('#albums-block').scrollIntoView({ block: 'start' });
        return;
      }
      $('[data-view="' + button.dataset.go + '"]').click();
    };
  });
  wireCinema();
}

function wireCinema() {
  const root = $('#viewer');
  let timer;
  const wake = () => {
    clearTimeout(timer);
    root.classList.remove('cinema-idle');
    if (root.hidden || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    timer = setTimeout(() => {
      if (root.querySelector('#viewer-stage img:not(.placeholder)') &&
          !root.querySelector('.viewer-info:not([hidden]), .open, :focus-visible, .zoomed, video')) {
        root.classList.add('cinema-idle');
      }
    }, 3200);
  };
  document.addEventListener('keydown', () => { if (!root.hidden) wake(); });
  for (const event of ['pointermove', 'pointerdown', 'focusin']) {
    root.addEventListener(event, wake, { passive: true });
  }
  new MutationObserver(() => {
    root.style.removeProperty('--cinema-tone');
    wake();
  }).observe(root, { attributes: true, attributeFilter: ['hidden'] });
  // Sample a tiny copy after decoding. No second network read or saved pixels.
  root.addEventListener('load', ({ target }) => {
    if (root.hidden || !target.matches('#viewer-stage img:not(.placeholder)')) return;
    wake();
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 1;
    try {
      const context = canvas.getContext('2d');
      context.drawImage(target, 0, 0, 1, 1);
      const [r, g, b] = context.getImageData(0, 0, 1, 1).data;
      root.style.setProperty('--cinema-tone', 'rgb(' + [r, g, b].join(',') + ')');
    } catch { root.style.removeProperty('--cinema-tone'); }
  }, true);
}
