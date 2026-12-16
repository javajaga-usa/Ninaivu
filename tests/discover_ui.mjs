/** Home's discovery shelves (5.8): shown when there is something in them,
 * left out when not, each card leading where it says; the TV slideshow of
 * one trip; and the optional colour themes.
 * @fixture several
 */
import { launch, signInAtHome, ok, done } from './harness.mjs';

const browser = await launch();
try {
  for (const width of [1280, 390]) {
    const mobile = width < 900;
    const page = await browser.newPage({
      viewport: { width, height: 844 }, serviceWorkers: 'block', reducedMotion: 'reduce',
    });
    const errors = [];
    page.on('pageerror', (error) => errors.push(error.message));
    await signInAtHome(page);
    await page.waitForSelector('#grid .cell');
    const id = Number(await page.getAttribute('#grid .cell[data-id]', 'data-id'));

    // The fixture has no faces, places or trips: nothing to show but what is.
    const real = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/discover');
    await page.click(mobile ? '#family-dock [data-go="home"]' : '#nav-home');
    const answer = await (await real).json();
    await page.waitForTimeout(200);
    for (const shelf of ['people', 'trips', 'places', 'activity']) {
      ok(`an empty ${shelf} shelf is left out at ${width}`,
        answer[shelf].length > 0 || await page.isHidden('#home-' + shelf));
    }

    // Shelves with something in them, as the server would send for a library
    // that has faces, a trip, a place and a new album.
    await page.route('**/api/discover', (route) => route.fulfill({
      contentType: 'application/json',
      body: JSON.stringify({
        older: [{ id, v: '', date: '2016-03-02', years_ago: 10, place: 'Ooty' }],
        people: [{ id: 7, name: 'Paati', face: null, count: 3 }],
        trips: [{ id: 5, place: 'Ooty', title: 'Ooty', started_at: 1457000000, ended_at: 1457200000,
          days: 3, count: 4, cover: id }],
        places: [{ city: 'Ooty', country: 'India', count: 4, cover: id, bounds: [11.3, 11.5, 76.6, 76.8] }],
        activity: [{ kind: 'story', id, by: 'Amma', cover: id, at: Date.now() / 1000 }],
      }),
    }));
    await page.click(mobile ? '#family-dock [data-go="pictures"]' : '#nav-moments');
    await page.waitForSelector('#family-home', { state: 'hidden' });
    await page.click(mobile ? '#family-dock [data-go="home"]' : '#nav-home');
    await page.waitForSelector('#home-trips:not([hidden]) .home-card');
    for (const shelf of ['older', 'people', 'trips', 'places', 'activity']) {
      ok(`the ${shelf} shelf shows at ${width}`, await page.isVisible(`#home-${shelf} .home-card`));
    }
    ok('a person is a face or their initial', (await page.textContent('#home-people .home-card span')).trim() === 'P');
    const fits = await page.evaluate(() => {
      const home = document.querySelector('#family-home');
      return home.scrollWidth <= home.clientWidth + 1;
    });
    ok('the shelves fit across at ' + width, fits);

    // The TV slideshow of one trip asks the frame for that trip alone.
    const tv = page.locator('#home-trips .home-tv');
    if (await tv.count()) {
      const asked = page.waitForRequest((r) => new URL(r.url()).pathname === '/api/frame/next');
      await tv.first().click();
      ok('the slideshow is of that trip', new URL((await asked).url()).searchParams.get('occasion') === '5');
      await page.keyboard.press('Escape');
      await page.waitForFunction(() => location.hash !== '#frame');
    }

    // A trip card opens the gallery on that trip.
    await page.click('#home-trips .home-card');
    await page.waitForSelector('#family-home', { state: 'hidden' });
    // The filter bar is drawn once the trip's photographs come back.
    const filtered = await page.waitForSelector('#filter-bar:not([hidden])', { timeout: 15000 })
      .then(() => true, () => false);
    ok('the trip is the gallery filter', filtered);
    await page.unroute('**/api/discover');

    // The colour themes go round and stay on this device.
    if (mobile) await page.click('#topbar-more, .topbar-more-btn').catch(() => {});
    await page.evaluate(() => document.querySelector('#accent-btn').click());
    const accent = await page.evaluate(() => document.documentElement.dataset.accent);
    ok('a colour theme is chosen', accent === 'peacock', accent);
    await page.reload({ waitUntil: 'networkidle' });
    ok('the colour theme stays', await page.evaluate(() => document.documentElement.dataset.accent) === 'peacock');
    for (let n = 0; n < 4; n++) await page.evaluate(() => document.querySelector('#accent-btn').click());
    ok('round to the standard colours', await page.evaluate(() => !document.documentElement.dataset.accent));

    ok('no page exceptions at ' + width, !errors.length, errors.join(', '));
    await page.close();
  }
} finally {
  await done(browser);
}
