/**
 * The Health page's Backup health: the library and every place a copy is
 * kept, each on its own row, with uploaded, checked and restored told apart,
 * the policy and whether the totals add up (ninaivu/copies/health.py).
 * Opening the page sends and checks nothing.
 *
 *   node tests/backup_health_ui.mjs   (wants the console up)
 * @fixture several
 */
import { launch, ok, done, signInAtConsole } from './harness.mjs';

const b = await launch();
const errs = [];
const context = await b.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
const page = await context.newPage();
page.on('pageerror', (e) => errs.push(e.message));
await signInAtConsole(page);

const asked = await page.evaluate(async () => (await fetch('/api/admin/backup-health')).json());
ok('the console answers for every place',
  Array.isArray(asked.places) && asked.places.map((p) => p.name).join() === 'library,mirror,drive,offsite,secondary',
  JSON.stringify(asked).slice(0, 300));
ok('the totals add up', asked.reconciles === true, JSON.stringify(asked.checks));

async function open() {
  await page.click('#tab-groups button[data-group="backup"]').catch(() => {});
  await page.click('#tabs button[data-tab="health"]');
  await page.waitForFunction(() => document.querySelectorAll('#bh-rows tr').length > 0,
    null, { timeout: 15000 });
}

await open();
const rows = await page.$$eval('#bh-rows tr th', (nodes) => nodes.map((n) => n.firstChild.textContent.trim()));
ok('one row for the library and one for each copy', rows.length === 5, JSON.stringify(rows));
ok('the library comes first, named as the originals', rows[0] === 'Library (the originals)', rows[0]);
ok('each copy named as the household knows it',
  rows.includes('Second disk') && rows.includes('Off-site copy') && rows.includes('Google Drive'),
  JSON.stringify(rows));
const heads = await page.$$eval('#bh-table thead th', (nodes) => nodes.map((n) => n.textContent.trim()));
ok('uploaded, checked and restored are columns of their own',
  heads.includes('Uploaded') && heads.includes('Checked') && heads.includes('Restored'), JSON.stringify(heads));
const policy = (await page.textContent('#bh-policy')).trim();
ok('the policy is said', policy.includes('copies besides the library'), policy);
const head = (await page.textContent('#bh-headline')).trim();
ok('the headline says how the photographs are kept', head.length > 0, head);
if (asked.gaps?.none) {
  await page.click('#bh-none');
  await page.waitForFunction(() => !document.querySelector('#bh-list').hidden, null, { timeout: 10000 });
  const items = await page.$$eval('#bh-list li', (nodes) => nodes.length);
  ok('the photographs with no copy can be listed', items > 0, String(items));
}
if (process.env.SHOT) await page.locator('#bh-block').screenshot({ path: `${process.env.SHOT}-en.png` });

/* ---------- in Tamil ---------- */
await page.evaluate(() => { localStorage.setItem('ninaivu.lang', 'ta'); });
await page.reload();
await open();
const tamil = await page.$$eval('#bh-rows tr th', (nodes) => nodes.map((n) => n.firstChild.textContent.trim()));
ok('in Tamil, the places are named in Tamil', tamil[0] === 'நூலகம் (மூலக் கோப்புகள்)', JSON.stringify(tamil));

ok('no script errors', errs.length === 0, errs.join('\n'));
await done(b);
