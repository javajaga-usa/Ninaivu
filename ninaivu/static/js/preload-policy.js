/* Adaptive thumbnail preloading policy for Ninaivu.
 * Kept separate from the grid so the heuristics are deterministic and easy to test.
 */

const FLING_PX_MS = 5;

export function connectionProfile({
  connection = globalThis.navigator?.connection,
  deviceMemory = globalThis.navigator?.deviceMemory,
  touch = typeof globalThis.matchMedia === 'function'
    ? globalThis.matchMedia('(hover: none)').matches : false,
} = {}) {
  const effective = connection?.effectiveType || '';
  const lean = Boolean(connection?.saveData)
    || effective === '2g' || effective === 'slow-2g';
  const lowMemory = Number(deviceMemory || 4) <= 2;

  if (lean) {
    return {
      lean: true, touch, lowMemory,
      aheadScreens: 1.5, behindScreens: 0,
      concurrency: 1,
    };
  }

  let aheadScreens = touch ? 5 : 8;
  let behindScreens = touch ? 2 : 3;
  let concurrency = touch ? 2 : 3;

  if (lowMemory) {
    aheadScreens *= 0.6;
    behindScreens *= 0.5;
    concurrency = Math.min(concurrency, 2);
  }

  return {
    lean: false, touch, lowMemory,
    aheadScreens, behindScreens, concurrency,
  };
}

export function predictionMs(speed) {
  const value = Math.abs(speed);
  if (value >= FLING_PX_MS) return 0;
  if (value < 0.4) return 1400;
  if (value < 1.5) return 900;
  if (value < 3) return 600;
  return 450;
}

export function interleaveDirectional(ahead, behind, aheadRatio = 2) {
  const result = [];
  let i = 0;
  let j = 0;
  while (i < ahead.length || j < behind.length) {
    for (let n = 0; n < aheadRatio && i < ahead.length; n += 1) result.push(ahead[i++]);
    if (j < behind.length) result.push(behind[j++]);
  }
  return result;
}

export function nextHopConcurrency(base) {
  if (!globalThis.performance?.getEntriesByType) return base;
  const resources = globalThis.performance.getEntriesByType('resource');
  for (let i = resources.length - 1; i >= Math.max(0, resources.length - 50); i -= 1) {
    const protocol = resources[i]?.nextHopProtocol || '';
    // One connection carries them all (Tailscale Serve, a reverse proxy):
    // more at once hides the round trip, which away from home is the cost.
    if (protocol === 'h2' || protocol === 'h3') return Math.min(8, base + 4);
  }
  return base;
}

/*
 * How long thumbnails take to come, watched as they come. A phone far from
 * home (the family in India, over Tailscale) waits a third of a second or
 * more for every one, however small, and fetches only a few at a time; the
 * grid then asks for pictures in a different order (grid.js planPictures).
 * Watched rather than guessed: navigator.connection, the only other sign,
 * says nothing of the distance and is missing in Safari.
 */
/** Thumbnails taking longer than this (ms, the middle of the last few) come
 *  from far away. On the house Wi-Fi they take 20 to 80 ms. */
export const FAR_MS = 200;
const WAIT_SAMPLES = 24;
/** Fewer than this and the link is not known yet. */
const WAIT_KNOWN = 6;
/** Quicker than this came from the browser's own copy, not over the link. */
const FROM_COPY_MS = 8;
const waits = [];
let watcher = null;

export function noteThumbWait(ms) {
  if (!(ms >= FROM_COPY_MS)) return;
  waits.push(ms);
  if (waits.length > WAIT_SAMPLES) waits.shift();
}

/**
 * Whether a finished request came over the link: not from the browser's own
 * copy (nothing transferred; a revalidation still sends its headers), and not
 * called off before an answer. A tile scrolled back to reads its picture from
 * the disk in a few milliseconds, and counted, a page of those made a phone
 * in India look as if it were at home.
 */
export function fromLink(entry) {
  if (!entry || !(entry.responseStart > 0)) return false;
  if (typeof entry.transferSize === 'number' && entry.transferSize === 0) return false;
  return true;
}

/**
 * How long a request waited on the link itself (ms): from being sent to the
 * first of its answer. Not the time it spent queued in the browser before
 * that: a jump at home asks for a hundred pictures at once, and the last of
 * them waits half a second for a free connection on a link 20 ms long.
 */
export function linkWait(entry) {
  if (entry.requestStart > 0 && entry.responseStart >= entry.requestStart) {
    return entry.responseStart - entry.requestStart;
  }
  return entry.duration;
}

/** Start watching, once; the thumbnails already fetched count too. */
export function watchThumbnails() {
  if (watcher || typeof globalThis.PerformanceObserver !== 'function') return;
  try {
    // An observer, not getEntriesByType: the browser keeps only the first
    // 250 entries for that, which a scroll uses up in seconds.
    watcher = new globalThis.PerformanceObserver((list) => {
      for (const entry of list.getEntries()) {
        if (!entry.name.includes('/api/thumb/') || !fromLink(entry)) continue;
        noteThumbWait(linkWait(entry));
      }
    });
    watcher.observe({ type: 'resource', buffered: true });
  } catch {
    watcher = null;
  }
}

/** The middle of the last few thumbnails' waits (ms), or null if not known. */
export function thumbWaitMs() {
  if (waits.length < WAIT_KNOWN) return null;
  const sorted = [...waits].sort((a, b) => a - b);
  return sorted[sorted.length >> 1];
}

/** Whether thumbnails are coming from far away (see FAR_MS). */
export function linkFar() {
  const wait = thumbWaitMs();
  return wait != null && wait >= FAR_MS;
}

/** Thumbnails quicker than this (ms) come from close by: the house Wi-Fi. */
export const NEAR_MS = 80;

/** Whether thumbnails are coming from close by, quickly (see NEAR_MS). */
export function linkNear() {
  const wait = thumbWaitMs();
  return wait != null && wait < NEAR_MS;
}

/** For the tests: forget what was seen. */
export function forgetThumbWaits() {
  waits.length = 0;
}

function idleSchedule(callback) {
  if (typeof globalThis.requestIdleCallback === 'function') {
    return globalThis.requestIdleCallback(callback, { timeout: 800 });
  }
  return globalThis.setTimeout(callback, 150);
}

function idleCancel(handle) {
  if (typeof globalThis.cancelIdleCallback === 'function') globalThis.cancelIdleCallback(handle);
  else globalThis.clearTimeout(handle);
}

/** The most finished pictures remembered, however recent. */
export const DONE_LIMIT = 20000;

export class AdaptivePreloader {
  constructor({ idle = () => true, profile = () => connectionProfile() } = {}) {
    this.idle = idle;
    this.profile = profile;
    this.queue = [];
    this.active = new Map();
    this.done = new Map();
    this.idleHandle = null;
    this.metrics = {
      requested: 0,
      completed: 0,
      cancelled: 0,
      failed: 0,
      preloadHits: 0,
      visibleRequests: 0,
    };
  }

  has(url) {
    return Boolean(url) && this.done.has(url);
  }

  markVisible(urls) {
    this.metrics.visibleRequests += 1;
    if (urls.some((url) => url && this.done.has(url))) this.metrics.preloadHits += 1;
  }

  snapshot() {
    const { requested, completed, cancelled, failed, preloadHits, visibleRequests } = this.metrics;
    return {
      requested, completed, cancelled, failed, preloadHits, visibleRequests,
      active: this.active.size,
      queued: this.queue.length,
      hitRate: visibleRequests ? preloadHits / visibleRequests : 0,
      usefulRate: requested ? preloadHits / requested : 0,
    };
  }

  clearOldDone() {
    if (this.done.size <= 5000) return;
    const keepAfter = performance.now() - 10 * 60 * 1000;
    for (const [url, at] of this.done) {
      if (at < keepAfter) this.done.delete(url);
      if (this.done.size <= 3500) break;
    }
    // Fast scrolling through a large library finishes thousands of pictures
    // in ten minutes, none of them old enough to go above, and the list grew
    // for as long as the tab was open. Past a hard limit the oldest go
    // whatever their age; a Map keeps them in the order they finished.
    if (this.done.size <= DONE_LIMIT) return;
    for (const url of this.done.keys()) {
      this.done.delete(url);
      if (this.done.size <= 3500) break;
    }
  }

  want(urls, { cancel = false, idleOnly = false, priority = 'warm' } = {}) {
    const unique = [...new Set(urls.filter(Boolean))];
    const wanted = new Set(unique);

    if (cancel) {
      const now = performance.now();
      for (const [url, entry] of this.active) {
        if (wanted.has(url)) continue;
        // Let an older request finish instead of aborting it on the last mile.
        if (now - entry.startedAt > 300) continue;
        entry.controller.abort();
        this.active.delete(url);
        this.metrics.cancelled += 1;
      }
    }

    this.clearOldDone();
    this.queue = unique
      .filter((url) => !this.active.has(url) && !this.done.has(url))
      .map((url) => ({ url, priority }));

    if (this.idleHandle != null) {
      idleCancel(this.idleHandle);
      this.idleHandle = null;
    }
    if (idleOnly) {
      this.idleHandle = idleSchedule(() => {
        this.idleHandle = null;
        this.pump();
      });
    } else {
      this.pump();
    }
  }

  pump() {
    if (!this.idle()) return;
    const limit = nextHopConcurrency(this.profile().concurrency);
    while (this.active.size < limit && this.queue.length && this.idle()) {
      const { url, priority } = this.queue.shift();
      if (this.done.has(url) || this.active.has(url)) continue;
      this.start(url, priority);
    }
  }

  start(url, priority) {
    const controller = new AbortController();
    const entry = { controller, startedAt: performance.now(), priority };
    this.active.set(url, entry);
    this.metrics.requested += 1;

    fetch(url, {
      signal: controller.signal,
      credentials: 'same-origin',
      cache: 'force-cache',
      priority: 'low',
    }).then(async (response) => {
      if (!response.ok) throw new Error(`thumbnail preload ${response.status}`);
      // Consume the body so the HTTP cache has a complete reusable response.
      await response.blob();
      this.done.set(url, performance.now());
      this.metrics.completed += 1;
    }).catch((error) => {
      if (error?.name !== 'AbortError') this.metrics.failed += 1;
    }).finally(() => {
      const current = this.active.get(url);
      if (current === entry) this.active.delete(url);
      this.pump();
    });
  }

  destroy() {
    if (this.idleHandle != null) idleCancel(this.idleHandle);
    this.idleHandle = null;
    this.queue = [];
    for (const entry of this.active.values()) entry.controller.abort();
    this.active.clear();
  }
}

export { FLING_PX_MS };
