/** Home and the mobile dock use the same signed-in library as the grid.
 * @fixture several
 */
import { launch, signInAtHome, ok, done } from './harness.mjs';

const browser = await launch();
try {
  for (const width of [1280, 390]) {
    const mobile = width < 900;
    const page = await browser.newPage({
      viewport: { width, height: 844 }, serviceWorkers: 'block',
      reducedMotion: 'reduce', colorScheme: mobile ? 'dark' : 'light',
    });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await signInAtHome(page);
    await page.waitForSelector('#grid .cell');
    ok('dock follows viewport ' + width, await page.isVisible('#family-dock') === mobile);
    const sample = page.waitForRequest((request) => {
      const url = new URL(request.url());
      return url.pathname === '/api/segments' && url.searchParams.get('limit') === '120';
    });
    await page.click(mobile ? '#family-dock [data-go="home"]' : '#nav-home');
    await sample;
    await page.waitForFunction(() => document.querySelector('#home-art img')?.naturalWidth > 0);
    const bounds = await page.evaluate(() => {
      const home = document.querySelector('#family-home');
      const play = document.querySelector('#home-play').getBoundingClientRect();
      const dock = document.querySelector('#family-dock').getBoundingClientRect();
      return { scroll: home.scrollWidth, client: home.clientWidth, left: play.left,
        right: play.right, viewport: innerWidth, bottom: play.bottom,
        limit: dock.height ? dock.top : innerHeight };
    });
    ok('Home fits at ' + width, bounds.scroll <= bounds.client + 1 && bounds.left >= 0
      && bounds.right <= bounds.viewport && bounds.bottom < bounds.limit, JSON.stringify(bounds));
    const cover = () => page.getAttribute('#family-home', 'data-cover');
    const first = await cover();
    await page.click('#home-next');
    ok('advance the cover', first !== await cover());
    await page.click('#home-prev');
    ok('return to the first cover', first === await cover());
    await page.click('#home-play');
    await page.waitForSelector('#viewer-stage img:not(.placeholder)');
    await page.keyboard.press('Escape');
    await page.waitForSelector('#viewer', { state: 'hidden' });
    await page.click('#home-resume');
    await page.waitForSelector('#family-home', { state: 'hidden' });
    await page.waitForSelector('#grid .cell');
    await page.click(mobile ? '#family-dock [data-go="home"]' : '#nav-home');
    await page.check('#home-start');
    await page.reload({ waitUntil: 'networkidle' });
    await page.waitForSelector('#home-play');
    ok('profile startup setting survives reload', await page.isChecked('#home-start'));
    await page.uncheck('#home-start');
    await page.click(mobile ? '#family-dock [data-go="pictures"]' : '#nav-moments');
    await page.waitForSelector('#grid .cell');
    ok('leaving Home removes its covers', await page.locator('#family-home img').count() === 0);
    if (mobile) {
      await page.click('#family-dock [data-go="albums"]');
      await page.waitForSelector('.shell.mobile-open #albums-block');
    }
    ok('no page exceptions at ' + width, !errors.length, errors.join(', '));
    await page.close();
  }
} finally {
  await done(browser);
}
