/**
 * The console's Dates tab: a look finds dates for photographs copied on one
 * day, each card says why, Accept moves one to its date, and Undo puts it back.
 *
 *   python tests/run_browser_tests.py tests/old_dates_ui.mjs
 * @fixture olddates
 */
import os from 'node:os';
import path from 'node:path';
import { launch, ok, done, signInAtConsole } from './harness.mjs';

const b = await launch();
const errs = [];
const context = await b.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
const page = await context.newPage();
page.on('pageerror', (e) => errs.push(e.message));
await signInAtConsole(page);
await page.waitForFunction(() => document.querySelector('#attention-headline')?.textContent.trim(),
  null, { timeout: 20000 });

await page.evaluate(() => document.querySelector('#tabs button[data-tab="old-dates"]').click());
await page.waitForSelector('[data-panel="old-dates"].active', { timeout: 10000 });
await page.click('#od-look');
const found = await page.waitForFunction(() => document.querySelectorAll('#od-grid .od-card').length >= 2,
  null, { timeout: 30000 }).then(() => true, () => false);
ok('a look offers dates for the photographs copied on one day', found);

const cards = await page.evaluate(() => [...document.querySelectorAll('#od-grid .od-card')].map((card) => ({
  name: card.querySelector('.st-name')?.textContent,
  date: card.querySelector('.od-date')?.textContent,
  why: card.querySelector('.od-why')?.textContent || '',
})));
const between = cards.find((c) => c.name === 'IMG_0105.JPG');
ok('the one the camera numbered between two dated ones takes their dates',
  between?.date === '2007-05-10' && /numbered/.test(between.why), JSON.stringify(between));
const wedding = cards.find((c) => c.name === 'Wedding 1987.jpg');
ok('the one named for its year is placed in that year', wedding?.date === 'about 1987', JSON.stringify(wedding));
await page.screenshot({ path: path.join(process.env.NINAIVU_SHOTS || os.tmpdir(), 'ninaivu-old-dates.png'), fullPage: true });

const id = await page.evaluate(async () => (await (await fetch('/api/old-dates')).json())
  .items.find((i) => i.filename === 'IMG_0105.JPG').id);
await page.evaluate((name) => [...document.querySelectorAll('#od-grid .od-card')]
  .find((card) => card.querySelector('.st-name')?.textContent === name)
  .querySelector('.od-actions .btn.primary').click(), 'IMG_0105.JPG');
const moved = await page.waitForFunction(async (asset) => {
  const item = await (await fetch(`/api/assets/${asset}`)).json().catch(() => ({}));
  return item.date_source === 'estimated' || (item.date || '').startsWith('2007');
}, id, { timeout: 10000, polling: 300 }).then(() => true, () => false);
ok('Accept moves it to its date in the index', moved);

await page.click('.od-state[data-state="accepted"]');
await page.waitForFunction(() => document.querySelectorAll('#od-grid .od-card').length === 1, null, { timeout: 10000 });
await page.click('#od-grid .od-actions .btn');
const back = await page.waitForFunction(async () =>
  (await (await fetch('/api/old-dates?state=accepted')).json()).total === 0,
null, { timeout: 10000, polling: 300 }).then(() => true, () => false);
ok('Undo puts it back', back);

ok('no page errors', errs.length === 0, errs.join('\n'));
await done(b);
