/**
 * Far from home, pictures are asked for where the screen will be when they
 * arrive (grid.js planPictures), and a fling let go comes to rest on a screen
 * that is not waiting behind the tiles it flew past.
 *
 * The app is reached here through a link with a 350 ms round trip
 * (slow_link.mjs), as from a phone reaching the Mac mini from India. A fling is let go and slows to a stop the way a phone's
 * does. Checked on every frame of it: only a few pictures are on their way at
 * once, and tiles that will be gone before theirs could come ask for nothing;
 * once it stops, the screen fills, and then sharpens. Then the same at home,
 * with nothing held back: no tile waits for its turn.
 *
 *   node tests/far_scroll_ui.mjs   (wants the family app up with a library of a
 *                                   few thousand photographs)
 * @fixture busy
 */
import { launch, ok, done, signInAtHome, HOME } from './harness.mjs';
import { slowLink } from './slow_link.mjs';

const b = await launch();
// No service worker: what it keeps would hide what the grid asks for.
const context = await b.newContext({
  viewport: { width: 1200, height: 800 }, deviceScaleFactor: 2, serviceWorkers: 'block',
});
const page = await context.newPage();
const errs = [];
page.on('pageerror', (e) => errs.push(e.message));
await page.addInitScript(() => {
  const add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function addEventListener(...rest) {
    if (!window.__grid && this && this.layout && this.mounted instanceof Map) window.__grid = this;
    return add.apply(this, rest);
  };
});


await signInAtHome(page);
const tallEnough = async () => {
  for (let i = 0; i < 90; i++) {
    const height = await page.evaluate(() => (window.__grid?.layout.cells.length > 1500
      ? document.querySelector('#grid').offsetHeight : 0));
    if (height > 30000) return height;
    await page.waitForTimeout(2000);
    await page.reload({ waitUntil: 'networkidle' });
  }
  return 0;
};
const height = await tallEnough();
ok('the gallery holds enough photographs to fling through', height > 30000, `height=${height}`);

// The sign-in cookie holds for every port of the same host.
const link = await slowLink(HOME, { rtt: 350, down: 2500000, up: 1000000 });
await page.goto(link.url, { waitUntil: 'load', timeout: 60000 });
// Over the slow link the page has loaded well before the gallery has its
// photographs and builds the grid; every step below reads the grid.
await page.waitForFunction(() => window.__grid?.scroller, null, { timeout: 60000, polling: 100 });

const helpers = () => {
  /** The tiles on screen: how many, and how many show a picture. */
  window.__screen = () => {
    const grid = window.__grid;
    const top = grid.scroller.scrollTop;
    const bottom = top + grid.scroller.clientHeight;
    let tiles = 0;
    let shown = 0;
    let sharp = 0;
    for (const [n, node] of grid.mounted) {
      const cell = grid.layout.cells[n];
      if (!cell || (cell.flags & 2) === 0 || cell.y + cell.h <= top || cell.y >= bottom) continue;
      tiles += 1;
      const img = node.firstElementChild;
      if (img && img.classList.contains('ready') && img.complete && img.naturalWidth > 0) {
        shown += 1;
        if ((img.getAttribute('src') || '').includes('s=640')) sharp += 1;
      }
    }
    return { tiles, shown, sharp };
  };
  /** A fling let go at *speed* px/ms, slowing by e^(-t/tau); on every frame,
   *  how many tiles' pictures were on their way and how many tiles waited. */
  window.__coast = (speed, tau) => new Promise((resolve) => {
    const grid = window.__grid;
    const scroller = grid.scroller;
    let start = 0;
    let last = 0;
    let most = 0;
    let held = 0;
    let frames = 0;
    const from = scroller.scrollTop;
    const step = (at) => {
      if (!start) { start = at; last = at; }
      const v = speed * Math.exp(-(at - start) / tau);
      scroller.scrollTop += v * Math.min(50, at - last);
      last = at;
      let loading = 0;
      let waiting = 0;
      for (const node of grid.mounted.values()) {
        const img = node.firstElementChild;
        if (node.deferred) waiting += 1;
        else if (img && !img.hidden && img.getAttribute('src') && !img.complete) loading += 1;
      }
      // Only while the grid counts it as scrolling: slower than a pixel or
      // so a frame, the scroll has stopped for the grid, which then asks for
      // everything on screen at once, as it should.
      if (grid.scrolling) {
        if (loading > most && loading > 8 && !window.__over) {
          window.__over = { v, loading, planned: grid.allowed != null, slowing: grid.slowing, fast: grid.fast };
        }
        most = Math.max(most, loading);
        held = Math.max(held, waiting);
        frames += 1;
      }
      if (v > 0.3) requestAnimationFrame(step);
      else resolve({ most, held, frames, travelled: scroller.scrollTop - from, start, end: at, over: window.__over });
    };
    requestAnimationFrame(step);
  });
};
await page.evaluate(helpers);

/* -- far from home ----------------------------------------------------- */

// Let the first screens come, so the grid has seen how long thumbnails take.
await page.waitForFunction(() => {
  const s = window.__screen();
  return s.tiles > 0 && s.shown === s.tiles;
}, null, { timeout: 20000, polling: 100 }).catch(() => {});
await page.evaluate(() => { window.__grid.scroller.scrollTop += 600; });
// …and everything asked for at rest arrive, so the fling starts with nothing
// on its way.
const quiet = () => page.waitForFunction(() => [...window.__grid.mounted.values()].every((node) => {
  const img = node.firstElementChild;
  return !img || img.hidden || !img.getAttribute('src') || img.complete;
}), null, { timeout: 30000, polling: 100 }).catch(() => {});
await quiet();
await page.waitForTimeout(1500);
await quiet();

await page.evaluate(() => {
  window.__thumbStarts = [];
  new PerformanceObserver((list) => {
    // Over the link only: a picture fetched ahead at rest comes from the
    // browser's own copy, and asks the far computer nothing.
    for (const e of list.getEntries()) {
      if (e.name.includes('/api/thumb/') && e.transferSize > 0) window.__thumbStarts.push(e.startTime);
    }
  }).observe({ type: 'resource' });
});
const far = await page.evaluate(() => window.__coast(10, 500));
await page.waitForTimeout(3000);       // what was asked for during it has come
const askedDuring = await page.evaluate(([from, to]) => window.__thumbStarts
  .filter((t) => t >= from && t <= to).length, [far.start, far.end]);
const tilesPassed = await page.evaluate((travelled) => {
  const grid = window.__grid;
  const top = grid.scroller.scrollTop;
  return grid.layout.cells.filter((c) => (c.flags & 2) && c.y >= top - travelled && c.y < top).length;
}, far.travelled);
ok('far from home, a fling has only a few pictures on their way at once',
  far.most <= 8, JSON.stringify(far));
ok('…and the tiles waiting their turn show their previews meanwhile', far.held > 0, JSON.stringify(far));
ok('…and asks the far computer for far fewer pictures than the tiles it flies past',
  askedDuring < tilesPassed / 2, `${askedDuring} asked, ${tilesPassed} tiles passed`);

const filled = await page.waitForFunction(() => {
  const s = window.__screen();
  return s.tiles > 0 && s.shown === s.tiles;
}, null, { timeout: 6000, polling: 50 }).then(() => true).catch(() => false);
ok('where it comes to rest, every tile gets its picture', filled,
  JSON.stringify(await page.evaluate(() => window.__screen())));
const sharpened = await page.waitForFunction(() => {
  const s = window.__screen();
  return s.tiles > 0 && s.sharp === s.tiles;
}, null, { timeout: 12000, polling: 100 }).then(() => true).catch(() => false);
ok('…and then the sharp one', sharpened, JSON.stringify(await page.evaluate(() => window.__screen())));

/* -- at home ------------------------------------------------------------- */

// A fresh page: what it has seen of the link is forgotten.
await page.goto(HOME, { waitUntil: 'networkidle' });
link.close();
await page.waitForFunction(() => window.__grid?.scroller, null, { timeout: 30000, polling: 100 });
await page.evaluate(helpers);
await page.waitForFunction(() => {
  const s = window.__screen?.();
  return s && s.tiles > 0 && s.shown === s.tiles;
}, null, { timeout: 20000, polling: 100 }).catch(() => {});
await page.evaluate(() => { window.__grid.scroller.scrollTop += 600; });
await page.waitForTimeout(1500);
const home = await page.evaluate(() => window.__coast(10, 500));
ok('at home, no tile waits for its turn', home.held === 0, JSON.stringify(home));

ok('no page errors', errs.length === 0, errs.join(' | '));
await done(b);
