/**
 * The timeline rail beside the gallery: its month marks, the marker and its
 * label, and dragging it (6.0, from app.js). It reads the grid's layout and
 * moves the grid; app.js connects it to the grid with connectScrubber().
 */

import * as i18n from '../i18n.js';
import { scrubberTicks, sectionAt } from '../layout.js';
import { $ } from '../ui.js';

let ctx = { grid: () => null };

/** What the rail needs of the gallery: the grid it belongs to. */
export function connectScrubber(context) {
  ctx = { ...ctx, ...context };
}

/** The rail's height when the marks were placed: read once there, not on
 *  every scroll frame, where reading it would force a layout. */
let scrubberRail = 0;

/** Each month mark, with where it sits on the rail in pixels. */
let scrubberMarks = [];

export function buildScrubber() {
  const scrubber = $('#scrubber');
  const track = $('#scrubber-track');
  const headers = ctx.grid().layout.headers;
  track.innerHTML = '';
  scrubberMarks = [];
  if (headers.length < 3 || ctx.grid().layout.height < ctx.grid().scroller.clientHeight * 2) {
    scrubber.hidden = true;
    return;
  }
  scrubber.hidden = false;

  // One tick per month, and never two ticks closer than 26px, so the rail
  // stays readable however dense the library is. Months are named, years are
  // written out where they change (see scrubberTicks in layout.js).
  // Placed where the marker will be when the grid is scrolled to that month:
  // the marker goes by scroll position, not by height, and a mark placed by
  // height sat a screen's worth below the month it named near the end.
  const total = Math.max(1, ctx.grid().layout.height - ctx.grid().scroller.clientHeight);
  const railHeight = Math.max(1, scrubber.clientHeight || ctx.grid().scroller.clientHeight);
  scrubberRail = railHeight;
  const locale = i18n.locale();
  const monthName = new Intl.DateTimeFormat(locale, { month: 'short' });
  const yearName = new Intl.DateTimeFormat(locale, { year: 'numeric' });

  for (const tick of scrubberTicks(headers, total, railHeight, 26)) {
    const mark = document.createElement('span');
    // Kept clear of the rail's ends, where half the label was cut off.
    mark.style.top = `clamp(7px, ${tick.frac * 100}%, calc(100% - 7px))`;
    mark.dataset.frac = String(tick.frac);
    if (tick.month) {
      const date = new Date(`${tick.month}-01T00:00:00`);
      mark.textContent = (tick.year ? yearName : monthName).format(date);
      mark.classList.toggle('year', tick.year);
    } else {
      mark.textContent = tick.key === 'match' ? i18n.t('Top') : i18n.t('Undated');
    }
    track.appendChild(mark);
    scrubberMarks.push({ mark, y: Math.max(7, Math.min(railHeight - 7, tick.frac * railHeight)) });
  }
  positionScrubber(ctx.grid().scroller.scrollTop /
    Math.max(1, ctx.grid().layout.height - ctx.grid().scroller.clientHeight));
  labelScrubber(sectionAt(ctx.grid().layout, ctx.grid().scroller.scrollTop + 40));
}

export function scrubbing() {
  return Boolean($('#scrubber')?.classList.contains('active'));
}

/** The marker's own label: the month and year it is on. Written only when
 *  the month changes — a scroll, or a drag of the handle, asks every frame —
 *  and with one formatter kept for the language in use: making one for each
 *  label cost more than everything else the rail does in a frame. */
let scrubberLabel = { key: null, locale: null, format: null };

export function labelScrubber(section) {
  if (!section) return;
  const locale = i18n.locale();
  const key = section.key === 'match' ? 'match'
    : /^\d{4}-\d{2}/.test(section.key) ? section.key.slice(0, 7) : 'unknown';
  if (key === scrubberLabel.key && locale === scrubberLabel.locale) return;
  if (locale !== scrubberLabel.locale || !scrubberLabel.format) {
    scrubberLabel.format = new Intl.DateTimeFormat(locale, { month: 'short', year: 'numeric' });
  }
  scrubberLabel.key = key;
  scrubberLabel.locale = locale;
  const label = $('#scrubber-thumb').querySelector('span');
  if (key === 'match') label.textContent = i18n.t('Best matches');
  else if (key === 'unknown') label.textContent = i18n.t('Undated');
  else label.textContent = scrubberLabel.format.format(new Date(`${key}-01T00:00:00`));
}

export function positionScrubber(ratio) {
  const thumb = $('#scrubber-thumb');
  const at = Math.max(0, Math.min(1, ratio));
  // Clamped like the marks, so the marker's own label is never cut in half
  // at either end of the rail. Moved with a transform: moving it with `top`
  // laid the page out again on every frame of a scroll or a drag.
  const rail = scrubberRail || 1;
  const thumbY = Math.max(12, Math.min(rail - 12, at * rail));
  thumb.style.transform = `translateY(${thumbY}px) translateY(-50%)`;
  // The marker carries the month it is on; a mark it would sit on top of
  // gives way, rather than showing through half-covered.
  for (const { mark, y } of scrubberMarks) {
    mark.classList.toggle('covered', Math.abs(y - thumbY) < 20);
  }
}

export function wireScrubber() {
  const scrubber = $('#scrubber');
  const thumb = $('#scrubber-thumb');
  let dragging = false;
  // Where the rail is, measured once when the handle is taken hold of: it
  // does not move during a drag, and measuring it on every move made the
  // browser lay the page out there and then.
  let rail = null;
  let hoverTimer = 0;

  const seek = (clientY) => {
    const rect = scrubber.getBoundingClientRect();
    ctx.grid().scrollToRatio((clientY - rect.top) / rect.height);
  };

  // While the handle is held the grid follows it showing each tile's colour,
  // and the pictures are fetched for where it is let go, or held still
  // (Grid.beginScrub) — not for every month it passes on the way.
  thumb.addEventListener('pointerdown', (event) => {
    if (event.button !== 0) return;
    dragging = true;
    clearTimeout(hoverTimer);
    rail = scrubber.getBoundingClientRect();
    scrubber.classList.add('active');
    thumb.setPointerCapture(event.pointerId);
    ctx.grid().beginScrub();
    event.preventDefault();
  });
  thumb.addEventListener('pointermove', (event) => {
    if (!dragging || !rail) return;
    ctx.grid().scrubTo((event.clientY - rail.top) / Math.max(1, rail.height));
  });
  const letGo = () => {
    if (!dragging) return;
    dragging = false;
    rail = null;
    scrubber.classList.remove('active');
    ctx.grid().endScrub();
  };
  thumb.addEventListener('pointerup', letGo);
  thumb.addEventListener('pointercancel', letGo);
  thumb.addEventListener('lostpointercapture', letGo);
  scrubber.addEventListener('click', (event) => {
    if (event.target === thumb || thumb.contains(event.target)) return;
    seek(event.clientY);
  });
  // A mouse resting on the rail is about to take the grid there: the
  // pictures around that place are fetched while it rests, so the jump
  // lands on a screen already drawn.
  scrubber.addEventListener('pointermove', (event) => {
    if (dragging || event.pointerType !== 'mouse') return;
    clearTimeout(hoverTimer);
    hoverTimer = setTimeout(() => {
      const rect = scrubber.getBoundingClientRect();
      const ratio = Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height));
      const max = Math.max(0, ctx.grid().layout.height - ctx.grid().scroller.clientHeight);
      ctx.grid().prefetchAround(max * ratio);
    }, 150);
  });
  scrubber.addEventListener('pointerleave', () => clearTimeout(hoverTimer));
  // The marker is placed in pixels along the rail, so a window made taller
  // or shorter places the marks and the marker again.
  if ('ResizeObserver' in window) {
    let railSeen = 0;
    new ResizeObserver(() => {
      const height = scrubber.clientHeight;
      if (!height || height === railSeen) return;
      railSeen = height;
      if (ctx.grid()?.layout && !scrubber.hidden) buildScrubber();
    }).observe(scrubber);
  }
}
