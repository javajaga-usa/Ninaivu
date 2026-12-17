/**
 * Starting the family app: the cover with its real steps, the offline shell,
 * and the offer to install it on a phone (6.0, from app.js).
 *
 * Nothing here knows about the gallery; app.js calls bootStep() as each
 * step really happens and bootDone() on every path that ends in a page.
 */

import * as i18n from '../i18n.js';
import { warmShell } from '../shell-cache.js';
import { $ } from '../ui.js';

/* The first load ---------------------------------------------------------
 *
 * Real steps, not a bar that fills on a timer. Each one moves when the thing
 * it names has actually happened, so the percentage is a fact rather than an
 * animation — and if a step never arrives, the bar stops where it stopped and
 * says what it is waiting for, which is the truth.
 *
 * The weights are roughly what each step costs on a large library, so the bar
 * does not race to 90% and then sit there.
 */
// The third item is a key, not a sentence: `i18n.t` is called where the line
// is put on screen, because this array is built as the file loads and the
// locale has not been fetched yet — translating here would freeze all four in
// English, and these are the first words anybody sees.
const BOOT_STEPS = [
  ['signed-in', 15, i18n.key('Checking who you are')],
  ['status', 30, i18n.key('Opening your library')],
  ['photographs', 85, i18n.key('Finding your photographs')],
  ['painted', 100, i18n.key('Almost there')],
];

let bootAt = 0;

export function bootStep(name) {
  const box = $('#boot');
  if (!box || box.hidden) return;
  const step = BOOT_STEPS.find((s) => s[0] === name);
  if (!step || step[1] <= bootAt) return;
  bootAt = step[1];
  const fill = $('#boot-fill');
  if (fill) fill.style.width = `${bootAt}%`;
  const percent = $('#boot-percent');
  if (percent) percent.textContent = `${bootAt}%`;
  const text = $('#boot-step');
  // The next step's name, because what it says it is doing should be the
  // thing it is waiting on, not the thing it has just finished.
  const next = BOOT_STEPS[BOOT_STEPS.indexOf(step) + 1];
  if (text && next) text.textContent = i18n.t(next[2]);
}

export function bootDone() {
  const box = $('#boot');
  if (!box || box.hidden) return;
  bootStep('painted');
  box.classList.add('done');
  // The rest of the shell, fetched quietly now that nobody is waiting.
  warmShell();
  // Left in the DOM for the length of the fade, then taken out so it can
  // never swallow a click.
  setTimeout(() => { box.hidden = true; }, 400);
}

// Whatever goes wrong, the cover comes off within this long. Every path that
// ends in something worth looking at calls bootDone itself; this is for the
// path nobody thought of, because an overlay that outlives its page is a
// worse bug than the empty page it replaced.
setTimeout(() => bootDone(), 30000);

/* Install the offline shell.
 *
 * It caches the app itself and the thumbnails this viewer has already been
 * served — nothing else. Originals, listings and anything from the console go
 * to the network every time, because those differ per person and a shared
 * tablet must not hand the next person the last one's gallery.
 *
 * Failure here is silent on purpose: an unsupported browser, a private
 * window, or a page served over plain HTTP on a non-localhost address all
 * refuse registration, and none of them is a reason to bother anybody.
 */
export function registerServiceWorker() {
  if (!('serviceWorker' in navigator)) return;
  navigator.serviceWorker.register('/sw.js').catch(dropStaleWorkers);
}

/* The browser would not fetch the worker. Most often that is a certificate it
   does not trust: a new computer, or a fresh portable copy with its own. A
   worker left from before then answers the home page with "Ninaivu is
   Offline" while the server is up, because it cannot reach the server either,
   so it is let go; a later visit that can fetch the worker registers it again. */
export function dropStaleWorkers() {
  navigator.serviceWorker.getRegistrations()
    .then((all) => all.forEach((registration) => registration.unregister()))
    .catch(() => {});
}

/** Opened on the tailnet address (Tailscale), away from home. */
export function onTailnet() {
  return location.hostname.endsWith('.ts.net');
}

/* Android's browsers offer to install the app themselves, through this event;
   iOS never does, so it is told how (below). */
export function setupAndroidInstallPrompt() {
  window.addEventListener('beforeinstallprompt', (event) => {
    event.preventDefault();
    let dismissed = false;
    try { dismissed = Boolean(localStorage.getItem('ninaivu:install-dismissed')); } catch { /* private window */ }
    const banner = document.getElementById('ios-install-banner');
    const install = document.getElementById('install-btn');
    if (dismissed || !banner || !install) return;
    const title = document.getElementById('ios-install-title');
    const desc = document.getElementById('ios-install-desc');
    if (title) title.textContent = i18n.t('Install Ninaivu');
    if (desc) desc.textContent = i18n.t('Open it from your home screen, like an app.');
    install.hidden = false;
    install.onclick = async () => {
      banner.hidden = true;
      event.prompt();
      await event.userChoice.catch(() => null);
    };
    document.getElementById('ios-install-close')?.addEventListener('click', () => {
      banner.hidden = true;
      try { localStorage.setItem('ninaivu:install-dismissed', '1'); } catch { /* private window */ }
    });
    banner.hidden = false;
  });
}

export function setupIOSInstallPrompt() {
  // A desktop-class iPad says "MacIntel" and has a touchscreen. So does an
  // Android phone emulated on a Mac, which is not an iPad.
  const isIPad = /iPad/.test(navigator.userAgent) ||
    (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1
      && !/Android/.test(navigator.userAgent));
  const isIPhone = /iPhone|iPod/.test(navigator.userAgent);
  const isIOS = (isIPhone || isIPad) && !window.MSStream;
  const isStandalone = window.navigator.standalone === true || window.matchMedia('(display-mode: standalone)').matches;
  if (!isIOS || isStandalone) return;

  const dismissed = localStorage.getItem('ninaivu:ios-install-dismissed');
  if (dismissed) return;

  const banner = document.getElementById('ios-install-banner');
  const title = document.getElementById('ios-install-title');
  const desc = document.getElementById('ios-install-desc');
  const closeBtn = document.getElementById('ios-install-close');
  if (!banner) return;

  if (isIPad) {
    if (title) title.textContent = i18n.t('Install Ninaivu on your iPad');
    if (desc) {
      desc.innerHTML = 'Tap <svg class="ios-share-glyph" viewBox="0 0 24 24"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13"/></svg> Share in Safari’s top toolbar, then select <strong>Add to Home Screen</strong> [+]';
    }
  } else {
    if (title) title.textContent = i18n.t('Install Ninaivu on your iPhone');
    if (desc) {
      desc.innerHTML = 'Tap <svg class="ios-share-glyph" viewBox="0 0 24 24"><path d="M4 12v8a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-8M16 6l-4-4-4 4M12 2v13"/></svg> Share below, then select <strong>Add to Home Screen</strong> [+]';
    }
  }

  setTimeout(() => {
    banner.hidden = false;
  }, 2500);

  closeBtn?.addEventListener('click', () => {
    banner.hidden = true;
    localStorage.setItem('ninaivu:ios-install-dismissed', '1');
  });
}

/** Everything a phone is offered once the app has started. */
export function offerInstall() {
  registerServiceWorker();
  setupIOSInstallPrompt();
  setupAndroidInstallPrompt();
}
