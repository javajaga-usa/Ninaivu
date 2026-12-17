/** Home when answers come late or the view has little in it (plan NIN-008,
 * NIN-009): a library taken away or a person signed out while Home's
 * questions are still out leaves nothing of the old Home behind when the
 * answers land; the covers take older company from the date-diverse sample;
 * a view of only videos still has a Home; an empty view has none.
 * @fixture several
 */
import { launch, signInAtHome, ok, done } from './harness.mjs';

const isHome = (url) => {
  const { pathname, searchParams } = new URL(url);
  return (pathname === '/api/segments' && searchParams.get('limit') === '60')
    || pathname === '/api/discover' || pathname === '/api/discover/spread';
};

/** Hold Home's questions until `release()`; each is answered then with what
 *  the server said at the time it was asked. */
async function holdHome(page) {
  const held = [];
  let open;
  const gate = new Promise((resolve) => { open = resolve; });
  const asked = new Promise((resolve) => {
    page.route((url) => isHome(url.href), async (route) => {
      const answer = await route.fetch().catch(() => null);
      held.push(route.request().url());
      if (held.some((u) => new URL(u).pathname === '/api/segments')) resolve();
      await gate;
      try {
        if (answer) await route.fulfill({ response: answer });
        else await route.abort();
      } catch { /* the page called it off: that is the point */ }
    });
  });
  return { asked, release: () => open(), held };
}

async function homeIsEmpty(page) {
  return page.evaluate(() => {
    const home = document.querySelector('#family-home');
    const shelves = [...home.querySelectorAll('.home-row')].every((row) => !row.children.length);
    return home.hidden && shelves && !home.querySelector('img') && !home.dataset.cover;
  });
}

const browser = await launch();
try {
  for (const width of [1280, 390]) {
    const mobile = width < 900;
    const homeButton = mobile ? '#family-dock [data-go="home"]' : '#nav-home';
    const fresh = async () => {
      const page = await browser.newPage({
        viewport: { width, height: 844 }, serviceWorkers: 'block', reducedMotion: 'reduce',
      });
      page.errors = [];
      page.on('pageerror', (error) => page.errors.push(error.message));
      await signInAtHome(page);
      await page.waitForSelector('#grid .cell');
      return page;
    };

    // 1. The library goes away while Home's first page is still on its way.
    {
      const page = await fresh();
      const hold = await holdHome(page);
      await page.click(homeButton);
      await hold.asked;
      await page.route((url) => new URL(url.href).pathname === '/api/status', async (route) => {
        const answer = await route.fetch();
        const body = await answer.json();
        await route.fulfill({ response: answer, json: { ...body, has_library: false } });
      });
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
      await page.waitForSelector('#empty:not([hidden])');
      hold.release();
      await page.waitForTimeout(600);
      ok('a late Home answer is not drawn after the library went away at ' + width,
        await homeIsEmpty(page));
      ok('the gallery says there is no library at ' + width,
        (await page.textContent('#empty-title')).trim().length > 0
        && await page.locator('#grid .cell').count() === 0);
      ok('no page exceptions (library gone) at ' + width, !page.errors.length, page.errors.join(', '));
      await page.close();
    }

    // 2. The person is signed out (from the console, or the session ended)
    //    while Home's questions are out; their answers come back afterwards.
    {
      const page = await fresh();
      const hold = await holdHome(page);
      await page.click(homeButton);
      await hold.asked;
      await page.evaluate(async () => {
        await fetch('/api/auth/logout', { method: 'POST' });
        await window.__mv.api.albums().catch(() => {});
      });
      await page.waitForSelector('#gate:not([hidden])');
      hold.release();
      await page.waitForTimeout(600);
      ok('nothing of the last person\'s Home is left at ' + width, await homeIsEmpty(page));
      ok('no page exceptions (signed out) at ' + width, !page.errors.length, page.errors.join(', '));
      await page.close();
    }

    // 3. The covers take older company from the date-diverse sample. The
    //    first page is made to say there is more, as a large library's does.
    {
      const page = await fresh();
      const id = Number(await page.getAttribute('#grid .cell[data-id]', 'data-id'));
      await page.route((url) => isHome(url.href) && new URL(url.href).pathname === '/api/segments',
        async (route) => {
          const answer = await route.fetch();
          await route.fulfill({ response: answer, json: { ...(await answer.json()), next_offset: 60 } });
        });
      await page.route('**/api/discover/spread', (route) => route.fulfill({
        json: { items: [{ id, aspect: 150, v: '', swatch: '', day: '2004-05-06' }] },
      }));
      const spread = page.waitForRequest((r) => new URL(r.url()).pathname === '/api/discover/spread');
      await page.click(homeButton);
      await spread;
      await page.waitForFunction(() => document.querySelector('#home-art img')?.naturalWidth > 0);
      await page.waitForTimeout(300);
      const titles = new Set();
      const total = Number((await page.textContent('#home-position')).split('/')[1] || 1);
      for (let i = 0; i < total; i++) {
        titles.add(await page.textContent('#home-title'));
        if (total > 1) await page.click('#home-next');
      }
      ok('an older month is among the covers at ' + width,
        [...titles].some((t) => t.includes('2004')), [...titles].join(' | '));
      await page.close();
    }

    // 4. A profile that sees only videos still has covers; an empty view has
    //    no Home at all and says so.
    for (const shape of ['videos', 'empty']) {
      const page = await fresh();
      await page.route((url) => isHome(url.href) && new URL(url.href).pathname === '/api/segments',
        async (route) => {
          const answer = await route.fetch();
          const body = await answer.json();
          if (shape === 'empty') {
            body.segments = [];
            body.total = 0;
            body.next_offset = null;
          } else {
            for (const segment of body.segments) {
              for (const item of segment.items) item[2] = 1;
            }
          }
          await route.fulfill({ response: answer, json: body });
        });
      await page.click(homeButton);
      if (shape === 'videos') {
        await page.waitForFunction(() => document.querySelector('#home-art img'));
        ok('a view of only videos still has a Home at ' + width,
          await page.isVisible('#home-play'));
      } else {
        await page.waitForSelector('#empty:not([hidden])');
        ok('an empty view has no Home at ' + width, await homeIsEmpty(page));
      }
      ok(`no page exceptions (${shape}) at ` + width, !page.errors.length, page.errors.join(', '));
      await page.close();
    }
  }
} finally {
  await done(browser);
}
