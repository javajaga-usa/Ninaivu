/**
 * The gallery grid's tiles: making them, recycling them through the pool,
 * painting a photograph's tile (its picture, its badges, how long a video
 * runs) and drawing the band of tiles around the screen (6.0, from
 * grid-base.js). Methods of Grid, installed on it by grid-base.js; ``this``
 * is the grid.
 */

import { visibleRange } from './layout.js';
import { thumbUrl } from './api.js';
import * as i18n from './i18n.js';
import { LIVE_ICON } from './live.js';

/** Tiles kept, with their pictures, after they leave the screen: scrolling
 *  back to them is instant, with nothing to fetch or decode. More on a
 *  computer; a phone or tablet has less memory to keep them in. */
export const POOL_LIMIT = (typeof matchMedia === 'function' && matchMedia('(hover: none)').matches)
  ? 600 : 1200;

/** How long a thumbnail may take before the tile admits to loading. */
const SHIMMER_DELAY = 120;

/** A picture arriving within this of its tile being made is shown at once,
 *  with no fade: the tile was never seen empty, so there is nothing to ease
 *  from. A fade on every tile of a scroll, each at its own moment, read as
 *  flicker; the fade is kept for a tile that genuinely sat empty. */
const INSTANT_MS = 90;

const KIND_NAMES = ['picture', 'video', 'audio'];

/** Segment flags for a live photo and for a RAW+JPEG shot. */
const FLAG_LIVE = 256;

const FLAG_RAW = 512;

/** The top photograph of a photo stack; how many it holds is cell.stack. */
const FLAG_STACK = 1024;

/** Two cards, one behind the other: a stack. */
const STACK_ICON = '<svg viewBox="0 0 24 24"><rect x="3.5" y="7.5" width="13" height="13" rx="2.5"/><path d="M7.5 4h10A2.5 2.5 0 0 1 20 6.5v10"/></svg>';

const ICON = {
  video: '<svg viewBox="0 0 24 24"><path d="m8 5 11 7-11 7Z" fill="currentColor" stroke="none"/></svg>',
  audio: '<svg viewBox="0 0 24 24"><path d="M9 18V6l11-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/></svg>',
  // Only ever a glyph: a photograph with no picture to show, which is almost
  // always a damaged file.
  picture: '<svg viewBox="0 0 24 24"><rect x="3.5" y="4.5" width="17" height="15" rx="2"/><circle cx="9" cy="10" r="1.6"/><path d="m4 17 5-5 4 4 2.5-2.5L20 18"/></svg>',
  heart: '<svg viewBox="0 0 24 24"><path d="M12 20.5 4.5 13a4.6 4.6 0 0 1 6.5-6.5l1 1 1-1A4.6 4.6 0 0 1 19.5 13Z"/></svg>',
  globe: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="8"/><path d="M4 12h16M12 4a14 14 0 0 1 0 16 14 14 0 0 1 0-16"/></svg>',
  eyeOff: '<svg viewBox="0 0 24 24"><path d="M10.6 5.2A9.7 9.7 0 0 1 12 5c5 0 9 4.5 9 7a11 11 0 0 1-2.2 3.4M6.3 6.6C3.9 8.2 3 10.6 3 12c0 2.5 4 7 9 7 1.6 0 3-.4 4.3-1.1M3 3l18 18"/></svg>',
  check: '<svg viewBox="0 0 24 24"><path d="m5 12 5 5 9-9"/></svg>',
};

/** The sign for an item's kind, standing in for a picture it does not have. */
function glyphFor(kind) {
  const glyph = document.createElement('div');
  glyph.className = 'glyph';
  glyph.innerHTML = ICON[kind] || ICON.audio;
  return glyph;
}

export function formatDuration(seconds) {
  if (!seconds) return '';
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
}

export function formatSection(key, count) {
  if (key === 'match') return { title: i18n.t('Best matches'), sub: i18n.t('{count} results', { count }) };
  if (key === 'unknown') return { title: i18n.t('Undated'), sub: i18n.items(count) };
  const date = new Date(`${key}T00:00:00`);
  if (Number.isNaN(date.getTime())) return { title: key, sub: i18n.items(count) };
  const now = new Date();
  const sameYear = date.getFullYear() === now.getFullYear();
  return {
    title: date.toLocaleDateString(i18n.locale(), {
      weekday: 'short',
      day: 'numeric',
      month: 'long',
      ...(sameYear ? {} : { year: 'numeric' }),
    }),
    sub: i18n.items(count),
  };
}

/** Grid's methods for its tiles (grid-base.js puts them on Grid.prototype). */
export const tileMethods = {
  /**
   * The sharp picture for a tile that took the small one while the scroll
   * went on — once it has stopped, and only for tiles near the screen, so the
   * ones being looked at are not queued behind ones a screen further on.
   *
   * Fetched and decoded on the side first, and only then put in the tile.
   * Pointing a tile's <img> at a picture the browser does not have yet blanks
   * it in Safari — WebKit drops the old picture the moment the address
   * changes, where Chrome keeps it until the new one is ready — so after
   * every brisk scroll the whole screen blinked and came back sharp. A
   * picture already decoded is drawn in the same frame, in every browser.
   */
  sharpen(node, cell) {
    if (this.scrolling) return;
    const img = node.querySelector('img');
    const full = this.cellThumbUrl(cell);
    if (!full || !img || img.hidden || img.getAttribute('src') === full) return;
    const { top, height: view } = this.viewport();
    if (cell.y + cell.h < top - view / 2 || cell.y > top + view * 1.5) return;
    this.swapIn(node, cell, full);
  },

  /** Fetch and decode `url` on the side, then show it in the tile — which
   *  keeps the picture it has until then. See sharpen. */
  swapIn(node, cell, url) {
    if (node.pendingSrc === url) return;
    node.pendingSrc = url;
    const img = node.querySelector('img');
    const sharp = new Image();
    sharp.decoding = 'async';
    if ('fetchPriority' in sharp) sharp.fetchPriority = this.onScreen(cell) ? 'high' : 'auto';
    node.sideImage = sharp;
    const swap = () => {
      if (node.sideImage === sharp) node.sideImage = null;
      if (node.pendingSrc !== url) return;            // recycled, or wanted elsewhere
      node.pendingSrc = null;
      if (img.hidden || node.dataset.id !== String(cell.id) || !this.mounted.has(cell.n)) return;
      img.src = url;
    };
    sharp.onload = () => {
      const decoded = sharp.decode ? sharp.decode() : Promise.resolve();
      decoded.then(swap, swap);
    };
    sharp.onerror = () => {
      if (node.sideImage === sharp) node.sideImage = null;
      if (node.pendingSrc === url) node.pendingSrc = null;
    };
    sharp.src = url;
  },

  render() {
    this.renderView = { top: this.scroller.scrollTop, height: this.scroller.clientHeight };
    this.shownView = this.renderView;
    try {
      this.renderBand();
    } finally {
      this.renderView = null;
    }
  },

  /** One tile of the band: made, or brought up to date (see renderBand). */
  renderCell(cell, wanted) {
    wanted.add(cell.n);
    let node = this.mounted.get(cell.n);
    if (!node) {
      node = this.takeCell(cell);
      this.mounted.set(cell.n, node);
      this.container.appendChild(node);
      this.paintCell(node, cell);
    } else if (node.deferred && !this.holdPicture(cell)) {
      // Made while it had to wait for its picture (the rail's handle moving,
      // a slow link busy with others): its turn has come.
      this.paintCell(node, cell);
    } else {
      // Already mounted: reposition, and re-sync the state that can change
      // without the cell being remounted (selection, keyboard cursor).
      this.positionCell(node, cell);
      this.syncCellState(node, cell);
      this.sharpen(node, cell);
    }
  },

  renderBand() {
    // Dragging the date rail: the screen under the handle and no more. The
    // band ahead is for a scroll that is going to arrive there; a drag is as
    // likely to leave it behind the next frame.
    const deferring = this.deferPictures();
    const [top, bottom] = deferring ? this.screenBand() : this.band();
    const { cells, headers } = visibleRange(this.layout, top, bottom);

    const wanted = new Set();
    // The tiles on screen are made first, so their pictures are the first
    // asked for: after a jump (the date rail let go, Jump to a month) the
    // band is a screen or more each side of it, and made top to bottom the
    // rows above the screen went to the server before the rows on it.
    const { top: viewTop, height: viewHeight } = this.viewport();
    const later = [];
    for (const cell of cells) {
      if (cell.y + cell.h > viewTop && cell.y < viewTop + viewHeight) this.renderCell(cell, wanted);
      else later.push(cell);
    }
    for (const cell of later) this.renderCell(cell, wanted);
    for (const [index, node] of this.mounted) {
      if (!wanted.has(index)) {
        this.mounted.delete(index);
        this.releaseCell(node);
      }
    }

    const wantedHeads = new Set();
    for (const head of headers) {
      // Small days share a row (see layout.js), so a header is known by where
      // it sits across as well as down.
      const place = `${head.y}:${head.x || 0}`;
      wantedHeads.add(place);
      let node = this.mountedHeads.get(place);
      if (!node) {
        node = this.headPool.pop() || this.createHeader();
        this.mountedHeads.set(place, node);
        this.container.appendChild(node);
        const { title, sub } = formatSection(head.key, head.count);
        node.querySelector('.title').textContent = title;
        node.querySelector('.sub').textContent = sub;
        node.dataset.head = head.key;
        node.dataset.firstCell = String(head.firstCell);
        // A packed day's header is only as wide as its own photographs; a
        // pooled node may come back from one, so both ways are set.
        const packed = head.w != null;
        node.classList.toggle('packed', packed);
        node.style.width = packed ? `${head.w}px` : '';
        node.querySelector('.title').title = packed ? title : '';
        node.style.transform = `translate(${head.x || 0}px,${head.y}px)`;
      }
    }
    for (const [key, node] of this.mountedHeads) {
      if (!wantedHeads.has(key)) {
        this.mountedHeads.delete(key);
        node.remove();
        if (this.headPool.length < 40) this.headPool.push(node);
      }
    }
  },

  createCell() {
    const node = document.createElement('div');
    node.className = 'cell';
    node.setAttribute('role', 'listitem');
    node.tabIndex = -1;
    const img = document.createElement('img');
    img.decoding = 'async';
    img.draggable = false;
    img.alt = '';
    img.addEventListener('load', () => {
      clearTimeout(node.shimmerTimer);
      // Arrived almost at once: no fade (see INSTANT_MS).
      img.classList.toggle('instant',
        !!node.paintedAt && performance.now() - node.paintedAt < INSTANT_MS);
      img.classList.add('ready');
      node.classList.remove('loading');
      this.prefetcher.pump();
      this.pictureArrived(node);
    });
    img.addEventListener('error', () => {
      clearTimeout(node.shimmerTimer);
      node.classList.remove('loading');
      this.prefetcher.pump();
      // A thumbnail that will not load shows the sign for its kind, as an item
      // with none does. An empty square reads as the page still loading, or
      // the file being broken, and neither is usually true.
      if (!img.getAttribute('src') || node.querySelector('.glyph')) return;
      img.hidden = true;
      node.classList.add('audio-cell');
      node.appendChild(glyphFor(node.dataset.kind));
    });
    node.appendChild(img);

    const pick = document.createElement('button');
    pick.className = 'pick';
    pick.type = 'button';
    pick.setAttribute('aria-label', i18n.t('Select'));
    pick.innerHTML = ICON.check;
    node.appendChild(pick);
    return node;
  },

  createHeader() {
    const node = document.createElement('div');
    node.className = 'section-head';
    node.innerHTML = '<span class="title"></span><span class="sub"></span>'
      + '<button type="button" data-select-section></button>';
    node.querySelector('[data-select-section]').textContent = i18n.t('Select all');
    return node;
  },

  /** The smallest derivative that still covers the size this cell is drawn at —
   *  or, with `small`, the smallest there is, for a tile only flying past. */
  cellThumbUrl(cell, small = false) {
    if ((cell.flags & 2) === 0) return null;
    const need = Math.max(cell.w, cell.h) * (window.devicePixelRatio || 1);
    return thumbUrl(cell.id, !small && need > 300 ? 640 : 256, cell.v);
  },

  /**
   * Prefer the parked node that is still holding this very picture.
   *
   * Recycling any node and pointing it at a new URL means the browser decodes
   * the image again, and the tile spends a frame or two on the placeholder
   * even when the bytes are in cache — which is the flicker you see scrolling
   * back up through a library. A node that never stopped holding the right
   * picture has nothing to decode and nothing to wait for.
   */
  takeCell(cell) {
    // The sharp picture if a parked node holds it, else the small one: flying
    // past it is all that is wanted, and otherwise it stays on screen while
    // the sharp one comes in on the side (see paintCell), where a tile with
    // neither sits on its colour until it does.
    const urls = [this.cellThumbUrl(cell), this.cellThumbUrl(cell, true)];
    for (const url of urls) {
      const kept = url && this.parked.get(url);
      if (kept) {
        this.parked.delete(url);
        const at = this.pool.indexOf(kept);
        if (at >= 0) this.pool.splice(at, 1);
        return kept;
      }
    }
    const node = this.pool.pop();
    if (!node) return this.createCell();
    const src = node.querySelector('img')?.getAttribute('src');
    if (src) this.parked.delete(src);
    return node;
  },

  releaseCell(node, keep = this.pool.length < POOL_LIMIT) {
    this.stopLive(node);
    node.remove();
    clearTimeout(node.shimmerTimer);
    node.pendingSrc = null;
    // A sharper picture still on its way for a tile gone: stop it, as below.
    if (node.sideImage) {
      const side = node.sideImage;
      node.sideImage = null;
      if (!side.complete) side.removeAttribute('src');
    }
    if (keep) {
      node.className = 'cell';
      const img = node.querySelector('img');
      if (img) {
        // `ready` goes, because this node may be handed to a different
        // picture next; the src stays, because it may just as easily be
        // handed back to this one.
        img.classList.remove('ready');
        const src = img.getAttribute('src');
        // Still downloading: stop it. On a fast scroll these are the tiles
        // already gone past, and the browser fetches only a few at a time —
        // left running, they hold up the ones now coming on screen.
        if (src && !img.complete) img.removeAttribute('src');
        else if (src) this.parked.set(src, node);
      }
      this.pool.push(node);
    }
  },

  unmountAll() {
    // Every node is kept, whatever the pool's size: a relayout mounts most
    // of them again at once, each with the picture it already holds, and a
    // node dropped here came back as a tile on its colour, fading its own
    // picture in again. The pool is trimmed after the render (trimPool).
    for (const node of this.mounted.values()) this.releaseCell(node, true);
    // Anything not parked above is gone; the map must not outlive the pool.
    for (const [url, node] of this.parked) {
      if (!this.pool.includes(node)) this.parked.delete(url);
    }
    this.mounted.clear();
    for (const node of this.mountedHeads.values()) {
      node.remove();
      if (this.headPool.length < 40) this.headPool.push(node);
    }
    this.mountedHeads.clear();
  },

  syncCellState(node, cell) {
    node.classList.toggle('selected', this.selection.has(cell.id));
    node.classList.toggle('cursor', this.cursor === cell.n);
    node.setAttribute('aria-selected', String(this.selection.has(cell.id)));
  },

  positionCell(node, cell) {
    // A plain translate, not translate3d: a tile does not move while the
    // grid scrolls (the scroller moves it), so a layer of its own bought
    // nothing, and hundreds of them — one GPU texture per tile — had an
    // iPhone dropping and redrawing tiles as it ran short of memory.
    node.style.transform = `translate(${cell.x}px,${cell.y}px)`;
    node.style.width = `${cell.w}px`;
    node.style.height = `${cell.h}px`;
  },

  paintCell(node, cell) {
    if (node.dataset.id !== String(cell.id) || node.dataset.liveVersion !== String(cell.v ?? '')) {
      this.stopLive(node);
    }
    node.dataset.liveVersion = String(cell.v ?? '');
    this.positionCell(node, cell);
    node.dataset.id = String(cell.id);
    node.dataset.n = String(cell.n);

    const kind = KIND_NAMES[cell.kind] || 'picture';
    node.dataset.kind = kind;
    const hasThumb = (cell.flags & 2) !== 0;
    const favorite = (cell.flags & 1) !== 0;

    this.syncCellState(node, cell);
    node.classList.toggle('audio-cell', !hasThumb);

    // Clear previous badges without touching the img/pick nodes.
    node.querySelectorAll('.badge, .glyph, .label').forEach((n) => n.remove());

    const img = node.querySelector('img');
    // Its own colour until the picture arrives: a fast scroll shows a mosaic
    // of the right colours rather than a wall of grey.
    node.style.backgroundColor = hasThumb && cell.swatch ? `#${cell.swatch}` : '';
    node.deferred = false;
    if (hasThumb) {
      img.hidden = false;
      // Already holding the sharp one: keep it. Made while the scroll goes
      // on: the small one, a quarter of the bytes and usually fetched ahead
      // already, sharpened once the scroll stops (see settle) — the way
      // Photos shows its small pictures while the finger is moving. On a
      // phone every tile wants the sharp one (a Retina screen makes a small
      // tile a large picture), so a scroll fetching sharp ones outran the
      // network at any pace and met its tiles still empty.
      const full = this.cellThumbUrl(cell);
      const current = img.getAttribute('src');
      const url = current === full || !this.wantsSmall() ? full : this.cellThumbUrl(cell, true);
      // Holding this very picture, sharp or small, and decoded: it stays on
      // screen, and a sharper one comes in on the side (swapIn). Pointing the
      // tile straight at the new address dropped the tile to its colour and
      // faded the picture back in — in Safari, which blanks an image the
      // moment its address changes, even when the browser had it already.
      const holds = (current === full || current === this.cellThumbUrl(cell, true))
        && img.complete && img.naturalWidth > 0;
      // The date rail's handle is moving: a tile already holding its picture
      // shows it, any other shows its colour and waits until the handle stops
      // (see beginScrub). Its <img> keeps whatever picture it held, hidden, so
      // the pool can still hand it back to that one.
      node.deferred = !holds && this.holdPicture(cell);
      if (node.deferred) {
        img.classList.remove('ready', 'instant');
        node.classList.remove('loading');
        clearTimeout(node.shimmerTimer);
      } else {
        // On screen first. Not "low" for the rest: the band ahead is where the
        // scroll is going, and a low hint let the browser hold those back until
        // they arrived on screen still empty.
        img.fetchPriority = this.onScreen(cell) ? 'high' : 'auto';

        // A recycled node usually comes back holding the very picture it is
        // being asked for again: scrolling down a row and back up is the
        // ordinary case, and the pool hands out the most recently released node
        // first. Clearing `ready` and re-assigning the same src there dropped
        // the tile to a shimmer and faded in a picture the browser already had
        // decoded — the flicker while scrolling was ours, not the network's.
        //
        // A thumbnail URL carries a version that changes whenever the bytes
        // change, so an image that is already here and decoded is by definition
        // the right one. Only a different picture, or one that failed, is worth
        // fetching again.
        if (holds) {
          if (current !== url) this.sharpen(node, cell);
        } else if (current !== url || (img.complete && !img.naturalWidth)) {
          img.src = url;
        }
        // A picture that is already here and decoded is shown at once.
        const shown = holds || (img.complete && img.naturalWidth > 0);
        img.classList.toggle('ready', shown);
        img.classList.remove('instant');
        node.paintedAt = shown ? 0 : performance.now();
        node.classList.remove('loading');
        clearTimeout(node.shimmerTimer);

        // Otherwise, wait before admitting to a wait. A thumbnail the browser
        // has cached is decoded within a frame or two, and a shimmer that
        // appears and disappears inside a tenth of a second is not information —
        // it is the flicker. Only a load that is genuinely slow gets to say so.
        // A tile showing its colour is already saying a picture is coming.
        if (!shown && !cell.swatch) {
          node.shimmerTimer = setTimeout(() => {
            if (!img.complete) node.classList.add('loading');
          }, SHIMMER_DELAY);
        }
      }
    } else {
      img.hidden = true;
      img.removeAttribute('src');
      node.classList.remove('loading');
      node.appendChild(glyphFor(kind));
    }

    const live = kind === 'picture' && (cell.flags & FLAG_LIVE) !== 0;
    node.classList.toggle('is-live', live);
    if (!live) this.stopLive(node);
    if (kind !== 'picture') {
      const badge = document.createElement('span');
      badge.className = 'badge kind';
      badge.innerHTML = ICON[kind];
      node.appendChild(badge);
    } else if (live) {
      const badge = document.createElement('span');
      badge.className = 'badge kind live';
      badge.title = i18n.t('Live Photo');
      badge.innerHTML = LIVE_ICON;
      node.appendChild(badge);
    }
    if ((cell.flags & FLAG_RAW) !== 0) {
      const badge = document.createElement('span');
      badge.className = 'badge raw';
      badge.title = i18n.t('RAW kept with this photo');
      badge.textContent = 'RAW';
      node.appendChild(badge);
    }
    if ((cell.flags & FLAG_STACK) !== 0 && cell.stack > 1) {
      const badge = document.createElement('span');
      badge.className = 'badge stack-count';
      badge.title = i18n.t('{n} photos in this stack', { n: cell.stack });
      badge.innerHTML = `${STACK_ICON}<span>${cell.stack}</span>`;
      node.appendChild(badge);
    }
    if (cell.dur) {
      const badge = document.createElement('span');
      badge.className = 'badge dur';
      badge.textContent = formatDuration(cell.dur);
      node.appendChild(badge);
    }
    if (favorite) {
      const badge = document.createElement('span');
      badge.className = 'badge fav';
      badge.innerHTML = ICON.heart;
      node.appendChild(badge);
    }

    // Visibility, for the admins who set it (flags 64 = public, 128 = hidden).
    if (this.showVisibility && (cell.flags & 192)) {
      const badge = document.createElement('span');
      const isPublic = (cell.flags & 64) !== 0;
      badge.className = `badge vis ${isPublic ? 'is-public' : 'is-hidden'}`;
      badge.title = isPublic ? i18n.t('Visible to everyone') : i18n.t('Hidden — admins only');
      badge.innerHTML = isPublic ? ICON.globe : ICON.eyeOff;
      node.appendChild(badge);
    }
  },

  refreshCell(id) {
    for (const [index, node] of this.mounted) {
      const cell = this.layout.cells[index];
      if (cell && cell.id === id) this.paintCell(node, cell);
    }
  },
};
