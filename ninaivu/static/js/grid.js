/*
 * The gallery grid: grid-base.js draws and recycles the tiles; this layer
 * decides what to fetch ahead and in what order (preload-policy.js).
 *
 *  - While scrolling: the next stretch the way it is going, further the slower
 *    it goes; nothing queued during a fling, and what is on its way may land.
 *  - On stopping: the nearest 300 thumbnails each way (PREFETCH_COUNT), two
 *    ahead for every one behind; the same around the date rail and Jump to.
 *  - Fetches can be called off when the scroll really turns round, go two to
 *    three at a time (more over HTTP/2) and only while on-screen tiles have
 *    their pictures.
 *  - Sharpening after a stop starts with the tiles in the middle of the screen.
 *  - Every tile has a blurred preview of its photograph before the photograph
 *    itself (placeholder.js), asked for a few hundred at a time and further
 *    ahead the faster the scroll: on a slow link a fling outruns the pictures,
 *    but never the previews, so no tile goes by empty.
 *  - Far from home (thumbnails taking a third of a second each, a few at a
 *    time), pictures are asked for where the screen will be when they arrive,
 *    a few at a time, nearest first, rather than for every tile as it is made:
 *    the ones for tiles that would be gone by then used to fill the queue, and
 *    a fling let go came to rest on a screen still waiting behind them. A
 *    fling slowing down is followed to where it will stop (see travel).
 */

import {
  Grid as BaseGrid, mergeSegments,
  OVERSCAN, TRAILING, SETTLE_MS, PREFETCH_COUNT, MAX_AHEAD_SCREENS,
} from './grid-base.js';
import {
  AdaptivePreloader,
  connectionProfile,
  interleaveDirectional,
  linkFar,
  linkNear,
  nextHopConcurrency,
  predictionMs,
  thumbWaitMs,
  watchThumbnails,
  FLING_PX_MS,
} from './preload-policy.js';
import { visibleRange } from './layout.js';
import { Placeholders } from './placeholder.js';

const WARM_EVERY_MS = 160;
// A turn-round counts once it is this fast (px/ms) or has lasted two frames;
// one frame of trackpad wobble no longer throws away pictures on their way.
const REVERSE_PX_MS = 0.5;
/** How often, at most, the previews wanted are worked out again. */
const PREVIEW_EVERY_MS = 100;
/** Previews are asked for this far ahead, in time: two round trips on a slow
 *  link and the drawing, so a fling meets them already here… */
const PREVIEW_AHEAD_MS = 2500;
/** …and at least this many screens ahead, and never more than this. */
const PREVIEW_MIN_SCREENS = 4;
const PREVIEW_MAX_SCREENS = 40;
/** Once a scroll stops: this many screens on, and this many back. */
const PREVIEW_REST_AHEAD = 12;
const PREVIEW_REST_BEHIND = 6;
/** Far from home: pictures on their way at once, at most, during a fling
 *  (one more at a reading pace; more over HTTP/2, see nextHopConcurrency).
 *  Under the browser's six connections, for the previews (placeholder.js),
 *  which must never be stuck behind them. */
const FAR_AT_ONCE = 4;
/** Close by, how far ahead of a fling (ms of it) is fetched on the side. */
const NEAR_FLING_MS = 500;
/** …and tiles made this many screens ahead at most, waiting their turn. */
const FAR_AHEAD_SCREENS = 8;
/** A fling slowing down: how its slowing is measured (ms), never more than
 *  this; a scroll that slows for this many frames running is coasting. */
const COAST_MIN_MS = 120;
const COAST_MAX_MS = 2000;
const COAST_FRAMES = 3;

function now() {
  return performance.now();
}

export class Grid extends BaseGrid {
  constructor(scroller, container) {
    super(scroller, container);
    this.turning = 0;
    this.sharpenQueue = new Map();
    this.sharpenFrame = null;
    this.prefetcher = new AdaptivePreloader({
      idle: () => !this.tilesLoading(),
      profile: () => connectionProfile(),
    });
    this.previewAt = 0;
    this.previewCells = new Map();      // id -> cell, for the ids asked about
    this.previews = new Placeholders({
      onReady: (ids) => this.showPreviews(ids),
      onConfirmed: (ids) => this.confirmThumbs(ids),
    });
    this.allowed = null;                // planPictures: the tiles whose turn it is
    this.lastSpeed = 0;
    this.slowing = 0;
    this.coastMs = 0;
    watchThumbnails();
  }

  profile() {
    return connectionProfile();
  }

  measureSpeed() {
    const at = now();
    const top = this.scroller.scrollTop;
    const elapsed = at - this.lastTime;
    let instant = 0;
    if (this.lastTime && elapsed > 0 && elapsed < 250) {
      instant = (top - this.lastTop) / elapsed;
      // The base grid's weighting: quick to notice a speed-up.
      this.velocity = this.velocity * 0.4 + instant * 0.6;
    } else {
      this.velocity = 0;
    }

    const way = instant < -0.12 ? -1 : instant > 0.12 ? 1 : this.direction;
    let reversed = false;
    if (way !== this.direction) {
      this.turning += 1;
      if (Math.abs(instant) > REVERSE_PX_MS || this.turning >= 2) {
        this.direction = way;
        this.turning = 0;
        reversed = true;
        // Drop work aimed the old way; requests near their end still land.
        this.prefetcher.want([], { cancel: true, priority: 'warm' });
      }
    } else {
      this.turning = 0;
    }
    // Moved more than two screens in one frame: a jump (the date rail let
    // go, Jump to a month), which asks for its whole screen at once.
    if (Math.abs(top - this.lastTop) > this.scroller.clientHeight * 2) this.jumped = true;
    this.lastTop = top;
    this.lastTime = at;
    this.fast = Math.abs(this.velocity) > FLING_PX_MS;
    this.followCoast(elapsed);

    if (!this.scrolling) {
      this.scrolling = true;
      this.container.classList.add('scrolling', 'no-hover');
    }
    clearTimeout(this.settleTimer);
    this.settleTimer = setTimeout(() => this.settle(), SETTLE_MS);
    this.warmAhead(at, reversed);
  }

  /**
   * How quickly the scroll is slowing: a finger let go, or a wheel's glide,
   * slows by about the same share every moment (speed × e^(-t/τ)), and τ
   * says where it will stop: speed × τ further on. Measured from frame to
   * frame; zero while the scroll is not slowing.
   */
  followCoast(elapsed) {
    const speed = Math.abs(this.velocity);
    if (elapsed > 0 && elapsed < 250 && this.lastSpeed > 0.3 && speed < this.lastSpeed) {
      const ratio = Math.max(speed, 0.001) / this.lastSpeed;
      const tau = Math.min(COAST_MAX_MS, Math.max(COAST_MIN_MS, -elapsed / Math.log(ratio)));
      this.coastMs = this.coastMs ? this.coastMs * 0.6 + tau * 0.4 : tau;
      this.slowing += 1;
    } else {
      this.coastMs = 0;
      this.slowing = 0;
    }
    this.lastSpeed = speed;
  }

  /** How far (px) the scroll will have gone in *ms*: as far as it is going
   *  to, when it is coasting to a stop. */
  travel(ms) {
    const speed = Math.abs(this.velocity);
    if (this.slowing >= COAST_FRAMES && this.coastMs) {
      return speed * this.coastMs * (1 - Math.exp(-ms / this.coastMs));
    }
    return speed * ms;
  }

  band() {
    const band = this.nearBand();
    if (!this.scrolling || this.scrubbing || this.jumped || !linkFar()) return band;
    // Far from home: tiles made as far as the screen will be by the time a
    // picture asked for now arrives, so planPictures can ask for those first.
    const view = this.scroller.clientHeight;
    const top = this.scroller.scrollTop;
    const reach = Math.min(view * FAR_AHEAD_SCREENS, this.travel(thumbWaitMs()) + view);
    return this.direction >= 0
      ? [band[0], Math.max(band[1], top + view + reach)]
      : [Math.min(band[0], top - reach), band[1]];
  }

  nearBand() {
    const view = this.scroller.clientHeight;
    const speed = Math.abs(this.velocity);
    const lead = Math.max(OVERSCAN, view);
    const prediction = predictionMs(speed);
    const ahead = Math.min(lead + speed * prediction, lead + view * MAX_AHEAD_SCREENS);
    const behind = this.fast ? TRAILING : OVERSCAN;
    const top = this.scroller.scrollTop;
    return this.direction >= 0
      ? [top - behind, top + view + ahead]
      : [top - ahead, top + view + behind];
  }

  warmAhead(at, reversed = false) {
    // Dragging the date rail: nothing ahead of a place it will not stay.
    if (this.scrubbing) return;
    const profile = this.profile();
    // Close by, a fling has the next half second of it fetched on the side:
    // tiles made a screen ahead of one were made a tenth of a second before
    // they showed, too late on a phone to fetch and draw a picture.
    if (this.fast && !profile.lean && linkNear()) {
      if (!reversed && at - this.lastWarm < WARM_EVERY_MS) return;
      this.lastWarm = at;
      const [top, bottom] = this.band();
      const reach = Math.min(this.scroller.clientHeight * MAX_AHEAD_SCREENS * 2, this.travel(NEAR_FLING_MS));
      const urls = this.direction >= 0
        ? this.unmountedUrls(bottom, bottom + reach)
        : this.unmountedUrls(top - reach, top).reverse();
      this.prefetcher.want(urls, { cancel: true, priority: 'warm' });
      return;
    }
    // Far from home, planPictures chooses what is fetched while the scroll
    // goes on; more on the side only held those up.
    if (this.fast || profile.lean || linkFar()) {
      // Nothing queued is where a fling is going; what is on its way may land.
      this.prefetcher.want([], { priority: 'warm' });
      return;
    }
    if (!reversed && at - this.lastWarm < WARM_EVERY_MS) return;
    this.lastWarm = at;

    const view = this.scroller.clientHeight;
    const predicted = Math.abs(this.velocity) * predictionMs(this.velocity);
    const reach = Math.min(view * MAX_AHEAD_SCREENS, Math.max(view, predicted));
    const [top, bottom] = this.band();
    const urls = this.direction >= 0
      ? this.unmountedUrls(bottom, bottom + reach)
      : this.unmountedUrls(top - reach, top).reverse();
    this.prefetcher.want(urls, { cancel: reversed, priority: 'warm' });
  }

  /**
   * The thumbnails to keep ready around a stretch of the grid. Counted in
   * photographs, not screens: the nearest PREFETCH_COUNT (300) below and the
   * nearest 300 above, two the way it is going for every one behind, so big
   * tiles get as many as small ones. A lean link (Data Saver, 2G) gets the
   * profile's screen-sized plan: a screen and a half on, nothing behind.
   */
  readyAround(top, bottom, down = true, profile = this.profile()) {
    if (profile.lean) {
      const view = Math.max(1, this.scroller.clientHeight);
      return down
        ? this.unmountedUrls(bottom, bottom + view * profile.aheadScreens)
        : this.unmountedUrls(Math.max(0, top - view * profile.aheadScreens), top).reverse();
    }
    const count = profile.lowMemory ? PREFETCH_COUNT / 2 : PREFETCH_COUNT;
    const below = this.nearestUrls(bottom, 1, count);
    const above = this.nearestUrls(top, -1, count);
    const [ahead, behind] = down ? [below, above] : [above, below];
    return interleaveDirectional(ahead, behind, 2);
  }

  settle() {
    const profile = this.profile();
    this.velocity = 0;
    this.lastTime = 0;
    this.lastWarm = 0;
    this.fast = false;
    this.scrolling = false;
    this.lastSpeed = 0;
    this.slowing = 0;
    this.coastMs = 0;
    this.allowed = null;
    this.jumped = false;
    this.container.classList.remove('scrolling');

    // render() calls sharpen(); our override batches those calls center-first.
    this.render();

    const [top, bottom] = this.band();
    const down = this.direction >= 0;
    const urls = this.readyAround(top, bottom, down, profile);
    this.prefetcher.want(urls, {
      cancel: true,
      idleOnly: !profile.lean,
      priority: 'speculative',
    });
    this.wantPreviews({ resting: true });
  }

  prefetchAround(y) {
    const profile = this.profile();
    if (this.scrolling) return;
    const view = this.scroller.clientHeight;
    const top = Math.max(0, Math.min(y, Math.max(0, (this.layout.height || 0) - view)));
    // The previews first, even on a lean link: a few kilobytes, and the jump
    // then lands on the photographs' shapes rather than on bare colour.
    this.wantPreviews({ resting: true, at: top });
    if (profile.lean) return;
    // The date rail under the mouse, a month in Jump to: the same 300 each way.
    this.prefetcher.want(this.readyAround(top, top + view, true, profile), {
      cancel: true,
      idleOnly: true,
      priority: 'speculative',
    });
  }

  paintCell(node, cell) {
    node.cell = cell;
    const full = this.cellThumbUrl(cell);
    const small = this.cellThumbUrl(cell, true);
    this.prefetcher.markVisible([full, small]);
    const painted = super.paintCell(node, cell);
    this.applyPreview(node, cell);
    return painted;
  }

  render() {
    this.planPictures();
    super.render();
    this.wantPreviews();
  }

  /**
   * Far from home, while the scroll goes on: which tiles may ask for their
   * pictures this frame. A picture asked for now arrives a wait later (the
   * middle of the last few, see thumbWaitMs), when the screen will be
   * travel(wait) further on. Tiles that will have gone by then ask for
   * nothing, and one already on its way there is called off unless it is
   * nearly here; of the rest, those nearest where the screen will be go
   * first, a few at a time (FAR_AT_ONCE), and the others show their
   * previews and wait their turn (holdPicture). Close to home, or at rest,
   * every tile asks at once, as before.
   */
  planPictures() {
    this.allowed = null;
    if (!this.scrolling || this.scrubbing || this.jumped) return;
    const wait = thumbWaitMs();
    if (wait == null || !linkFar()) return;
    const view = this.scroller.clientHeight;
    const top = this.scroller.scrollTop;
    const down = this.direction >= 0;
    const travel = this.travel(wait);
    const soonTop = down ? top + travel : top - travel;
    const soonBottom = soonTop + view;
    const goneBy = (cell) => (down ? cell.y + cell.h <= soonTop : cell.y >= soonBottom);
    const at = now();

    let busy = 0;
    for (const node of this.mounted.values()) {
      const img = node.firstElementChild;
      if (!img || img.hidden || node.deferred || !img.getAttribute('src') || img.complete) continue;
      if (node.cell && goneBy(node.cell) && at - (node.paintedAt || at) < wait / 2) {
        // Still a long way off, for a tile that will be gone when it comes.
        img.removeAttribute('src');
        img.classList.remove('ready', 'instant');
        node.deferred = true;
        continue;
      }
      busy += 1;
    }

    const allowed = new Set();
    const waiting = [];
    const [from, to] = this.band();
    for (const cell of visibleRange(this.layout, from, to).cells) {
      if ((cell.flags & 2) === 0) continue;
      const node = this.mounted.get(cell.n);
      if (node && !node.deferred) continue;           // has its picture, or is fetching it
      const small = this.cellThumbUrl(cell, true);
      const full = this.cellThumbUrl(cell);
      if ((!node && (this.parked.has(small) || this.parked.has(full)))
          || this.prefetcher.has(small)) {
        allowed.add(cell.n);                           // here already: no wait
        continue;
      }
      if (goneBy(cell)) continue;
      const gap = cell.y + cell.h > soonTop && cell.y < soonBottom ? 0
        : cell.y >= soonBottom ? cell.y - soonBottom : soonTop - (cell.y + cell.h);
      waiting.push([gap, cell.y, cell]);
    }
    waiting.sort((a, b) => a[0] - b[0] || (down ? a[1] - b[1] : b[1] - a[1]));
    // One more at a reading pace. A fling not yet slowing outruns any picture
    // and needs every preview it can get: two then, for where it may stop.
    const coasting = this.slowing >= COAST_FRAMES;
    const most = this.fast && !coasting ? 2 : FAR_AT_ONCE + (this.fast ? 0 : 1);
    const room = nextHopConcurrency(most) - busy;
    for (let i = 0; i < room && i < waiting.length; i += 1) allowed.add(waiting[i][2].n);
    this.allowed = allowed;
  }

  holdPicture(cell) {
    if (super.holdPicture(cell)) return true;
    return this.allowed != null && !this.allowed.has(cell.n);
  }

  /** Far from home, a tile with nothing asks for the small picture even at
   *  rest: a quarter of the bytes, so the screen fills sooner, and sharpened
   *  once the whole screen has its pictures (see pictureArrived). */
  wantsSmall() {
    return this.scrolling || linkFar();
  }

  /** Whether a tile on screen is still waiting for its picture. */
  screenLoading() {
    const { top, height } = this.viewport();
    for (const node of this.mounted.values()) {
      const cell = node.cell;
      if (!cell || cell.y + cell.h <= top || cell.y >= top + height) continue;
      const img = node.firstElementChild;
      if (node.deferred) return true;
      if (img && !img.hidden && img.getAttribute('src') && !img.complete) return true;
    }
    return false;
  }

  pictureArrived() {
    // Far from home, the screen's last small picture in: sharpen them all.
    if (this.scrolling || !linkFar() || this.screenLoading()) return;
    for (const [n, node] of this.mounted) {
      const cell = this.layout.cells[n];
      if (cell && node.cell === cell) this.sharpen(node, cell);
    }
  }

  /**
   * The tile's blurred preview behind its <img>, until the picture covers it
   * (the picture fades in over it). None for a tile already holding its
   * picture, nor for one with no thumbnail, which shows its sign instead.
   */
  applyPreview(node, cell) {
    const img = node.firstElementChild;
    const url = (cell.flags & 2) !== 0 && img && !img.hidden && !img.classList.contains('ready')
      ? this.previews.get(cell.id) : '';
    const shows = url ? cell.id : null;
    if (node.previewOf === shows) return;
    node.previewOf = shows;
    node.style.backgroundImage = url ? `url("${url}")` : '';
  }

  /** Previews that have just arrived, onto the tiles already made for them. */
  showPreviews(ids) {
    const arrived = new Set(ids);
    const cells = this.layout.cells;
    for (const [n, node] of this.mounted) {
      const cell = cells[n];
      if (cell && arrived.has(cell.id) && node.dataset.id === String(cell.id)) this.applyPreview(node, cell);
    }
  }

  /**
   * The previews to have ready: the screen, then the stretch the scroll is
   * heading into, as far as two round trips at its speed reach (at least a
   * few screens), and a little behind. Once it has stopped, further both ways.
   * A preview is a couple of dozen bytes, so a fling, which fetches no
   * pictures ahead at all, still has them asked for well before it arrives.
   */
  wantPreviews({ resting = false, at: place = null } = {}) {
    const at = now();
    if (!resting && at - this.previewAt < PREVIEW_EVERY_MS) return;
    this.previewAt = at;
    const shown = this.shownView.height ? this.shownView : this.viewport();
    const view = shown.height;
    const top = place ?? shown.top;
    if (!view || !this.layout.cells.length) return;
    const profile = this.profile();
    let ahead;
    let behind;
    if (this.scrubbing) {
      // The date rail held: the screen under it and one either side.
      ahead = view;
      behind = view;
    } else if (resting) {
      ahead = view * (profile.lean ? 3 : PREVIEW_REST_AHEAD);
      behind = view * (profile.lean ? 1 : PREVIEW_REST_BEHIND);
    } else {
      ahead = Math.min(view * PREVIEW_MAX_SCREENS,
        Math.max(view * PREVIEW_MIN_SCREENS, Math.abs(this.velocity) * PREVIEW_AHEAD_MS));
      behind = view * 2;
    }
    const down = this.direction >= 0;
    const from = down ? top - behind : top - ahead;
    const to = down ? top + view + ahead : top + view + behind;
    const bottom = top + view;
    // Nearest first, the way it is going before the way it came.
    const distance = (cell) => {
      if (cell.y + cell.h > top && cell.y < bottom) return -1;
      const gap = cell.y >= bottom ? cell.y - bottom : top - (cell.y + cell.h);
      const behindIt = down ? cell.y < top : cell.y >= bottom;
      return behindIt ? gap * 3 : gap;
    };
    const cells = visibleRange(this.layout, from, to).cells
      .filter((cell) => (cell.flags & 2) !== 0 && this.previews.get(cell.id) === undefined)
      .map((cell) => [distance(cell), cell])
      .sort((a, b) => a[0] - b[0]);
    if (this.previewCells.size > 20000) this.previewCells.clear();
    const ids = [];
    for (const [, cell] of cells) {
      ids.push(cell.id);
      this.previewCells.set(cell.id, cell);
    }
    this.previews.want(ids);
  }

  /**
   * The server has just said, in answering for these previews, that this
   * viewer may see these items: the service worker can show their thumbnails
   * from the browser's own copy without asking the server about each one
   * again (static/sw.js), which on a slow link was a round trip per tile even
   * for pictures it already had.
   */
  confirmThumbs(ids) {
    const worker = navigator.serviceWorker?.controller;
    if (!worker) return;
    const urls = [];
    for (const id of ids) {
      const cell = this.previewCells.get(id);
      if (!cell) continue;
      const full = this.cellThumbUrl(cell);
      const small = this.cellThumbUrl(cell, true);
      if (full) urls.push(new URL(full, location.href).href);
      if (small && small !== full) urls.push(new URL(small, location.href).href);
    }
    if (urls.length) worker.postMessage({ type: 'ninaivu:checked', urls });
  }

  swapIn(node, cell, url) {
    this.prefetcher.markVisible([url]);
    return super.swapIn(node, cell, url);
  }

  sharpen(node, cell) {
    if (this.scrolling) return;
    const img = node.querySelector('img');
    const full = this.cellThumbUrl(cell);
    if (!full || !img || img.hidden || img.getAttribute('src') === full) return;
    // Far from home: not before every tile on screen has a picture at all,
    // and only those on it.
    if (linkFar() && (this.screenLoading() || !this.onScreen(cell))) return;

    const { top, height } = this.viewport();
    if (cell.y + cell.h < top - height / 2 || cell.y > top + height * 1.5) return;
    this.sharpenQueue.set(cell.n, { node, cell, full });
    if (this.sharpenFrame != null) return;
    this.sharpenFrame = requestAnimationFrame(() => this.flushSharpen());
  }

  flushSharpen() {
    this.sharpenFrame = null;
    if (this.scrolling || !this.sharpenQueue.size) {
      this.sharpenQueue.clear();
      return;
    }

    const { top, height } = this.viewport();
    const center = top + height / 2;
    const jobs = [...this.sharpenQueue.values()];
    this.sharpenQueue.clear();
    jobs.sort((a, b) => {
      const aCenter = a.cell.y + a.cell.h / 2;
      const bCenter = b.cell.y + b.cell.h / 2;
      const aOn = a.cell.y + a.cell.h > top && a.cell.y < top + height;
      const bOn = b.cell.y + b.cell.h > top && b.cell.y < top + height;
      if (aOn !== bOn) return aOn ? -1 : 1;
      return Math.abs(aCenter - center) - Math.abs(bCenter - center);
    });

    const visible = jobs.filter(({ cell }) => cell.y + cell.h > top && cell.y < top + height);
    const nearby = jobs.filter(({ cell }) => !(cell.y + cell.h > top && cell.y < top + height));
    for (const { node, cell } of visible) BaseGrid.prototype.sharpen.call(this, node, cell);

    const finishNearby = () => {
      if (this.scrolling) return;
      for (const { node, cell } of nearby) BaseGrid.prototype.sharpen.call(this, node, cell);
    };
    if (nearby.length) {
      if (typeof requestIdleCallback === 'function') requestIdleCallback(finishNearby, { timeout: 500 });
      else setTimeout(finishNearby, 80);
    }
  }

  destroy() {
    if (this.sharpenFrame != null) cancelAnimationFrame(this.sharpenFrame);
    this.sharpenQueue.clear();
    this.prefetcher.destroy();
    this.previews.destroy();
    // Base destroy calls prefetcher.want(); keep a harmless compatible object
    // for that final cleanup path after the adaptive controller is gone.
    this.prefetcher = { want() {}, pump() {} };
    super.destroy();
  }
}

export { mergeSegments };
