/**
 * The family app when the server goes away and comes back (6.0, from app.js).
 *
 * One place owns "is the server there": the offline notice, the banner, the
 * albums kept on this device, the retry every three seconds and the return.
 * app.js hands it what it needs of the gallery with connectConnection(),
 * the same way the sidebar, the search and the selection are connected.
 */

import * as i18n from '../i18n.js';
import { accountsApi } from '../accounts.js';
import { closeSavedAlbums, offerSavedAlbums } from '../offline-albums.js';
import { state } from '../store.js';
import { $, toast } from '../ui.js';
import { bootDone, onTailnet } from './startup.js';

let ctx = {
  grid: () => null, started: () => false, finishStartup: async () => {},
  applyHomeName: () => {}, refreshStatus: async () => {}, reload: async () => {},
  refreshFacets: async () => {}, loadMemories: async () => {},
};

/** What this module needs of the gallery: see app.js. */
export function connectConnection(context) {
  ctx = { ...ctx, ...context };
}

const refreshStatus = () => ctx.refreshStatus();
const reload = () => ctx.reload();
const refreshFacets = () => ctx.refreshFacets();
const loadMemories = () => ctx.loadMemories();

let reconnectTimer = null;
let isCheckingConnection = false;
let serverIsOffline = false;

/** Whether the offline notice is up (the server did not answer). */
export function isServerOffline() {
  return serverIsOffline;
}

export function isNetworkFailure(error) {
  if (!error) return false;
  if (error instanceof TypeError) return true;
  const msg = String(error.message || '').toLowerCase();
  return msg.includes('failed to fetch') ||
         msg.includes('networkerror') ||
         msg.includes('load failed') ||
         msg.includes('cannot reach') ||
         msg.includes('connection refused') ||
         msg.includes('504');
}

export function setServerOffline() {
  // Whatever else is true, the cover comes off: a boot overlay left over a
  // page that is telling somebody the server is unreachable hides the one
  // thing they need to read.
  bootDone();
  serverIsOffline = true;
  // Only the offline message is shown while the server is away (style.css).
  document.body.classList.add('is-offline');

  const banner = $('#offline-banner');
  if (banner) banner.hidden = false;
  const bannerText = $('#offline-banner-text');
  if (bannerText) bannerText.textContent = i18n.t('Ninaivu is offline at {host}. Reconnecting automatically…', { host: location.host });

  if (!ctx.grid()?.layout?.cells?.length) {
    const empty = $('#empty');
    if (empty) {
      empty.classList.add('offline');
      empty.hidden = false;
    }
    const skeleton = $('#skeleton');
    if (skeleton) skeleton.classList.remove('on');
    const title = $('#empty-title');
    // Worded as what is known, not as a diagnosis: a stopped server and a
    // certificate this browser does not trust fail identically from here, and
    // the offline copy of this page hides the browser's own certificate warning.
    if (title) title.textContent = i18n.t('Ninaivu is offline');
    const text = $('#empty-text');
    // On the tailnet address the likeliest cause is neither: Tailscale is off on
    // this device, and a certificate is not the answer there (it is a public one).
    const away = onTailnet();
    // A certificate is a possible cause only on HTTPS; on plain HTTP, the
    // default, it is the server or the network.
    const secure = location.protocol === 'https:';
    if (text) text.textContent = away
      ? `This device can’t reach Ninaivu at ${location.host}. Away from home it is reached through Tailscale, so check that Tailscale is on and connected on this device.`
      : secure
        ? `This browser can’t reach Ninaivu at ${location.host}. Either the Ninaivu server is stopped, or this browser doesn’t trust Ninaivu’s HTTPS certificate.`
        : `This browser can’t reach Ninaivu at ${location.host}. The Ninaivu server may be stopped, or this device may not be on the home network.`;
    const hint = $('#empty-hint');
    if (hint) {
      hint.hidden = false;
      hint.textContent = away
        ? i18n.t('Open the Tailscale app, connect, then retry. If Tailscale is connected, the Ninaivu server may be stopped.')
        : secure
          ? i18n.t('Check what the browser sees: a security warning means the certificate needs installing on this device; a “can’t reach this page” error means the server needs starting.')
          : i18n.t('Check that the Ninaivu computer is on and Ninaivu is running, and that this device is on the same Wi-Fi.');
    }
    const check = $('#empty-check');
    if (check) check.hidden = false;
    const action = $('#empty-action');
    if (action) {
      action.hidden = false;
      action.textContent = i18n.t('Retry Connection');
      action.onclick = () => checkConnection(true);
    }
  }

  const badge = $('#ai-badge');
  if (badge) {
    badge.textContent = i18n.t('Server offline');
    badge.className = 'ai-badge offline';
    badge.hidden = false;
  }

  const rootPath = $('#root-path');
  if (rootPath && (rootPath.textContent === i18n.t('No folder selected') || !state.status?.has_library)) {
    rootPath.textContent = i18n.t('Server offline');
  }

  // Albums kept on this device for when there is no signal: offered on the
  // banner, and opened at once when there is no gallery to show instead.
  offerSavedAlbums({ open: !ctx.grid()?.layout?.cells?.length }).catch(() => {});

  if (!reconnectTimer) {
    reconnectTimer = setInterval(() => checkConnection(false), 3000);
  }
}

export async function checkConnection(manual = false) {
  if (isCheckingConnection) return;
  isCheckingConnection = true;

  const retryBtn = $('#offline-retry-btn');
  const emptyAction = $('#empty-action');
  if (manual) {
    if (retryBtn) retryBtn.textContent = i18n.t('Checking…');
    if (emptyAction && $('#empty')?.classList.contains('offline')) emptyAction.textContent = i18n.t('Checking…');
  }

  try {
    const auth = await accountsApi.state();
    if (reconnectTimer) {
      clearInterval(reconnectTimer);
      reconnectTimer = null;
    }
    serverIsOffline = false;
    document.body.classList.remove('is-offline');
    closeSavedAlbums();

    const banner = $('#offline-banner');
    if (banner) banner.hidden = true;
    const empty = $('#empty');
    if (empty?.classList.contains('offline')) {
      empty.classList.remove('offline');
      empty.hidden = true;
    }
    const hint = $('#empty-hint');
    if (hint) hint.hidden = true;
    const check = $('#empty-check');
    if (check) check.hidden = true;

    toast(i18n.t('Connected to Ninaivu server.'));

    if (!ctx.started()) {
      await ctx.finishStartup(auth);
    } else {
      ctx.applyHomeName(auth);
      await refreshStatus();
      await Promise.all([reload(), refreshFacets(), loadMemories()]);
    }
  } catch {
    if (manual) {
      toast(i18n.t('Server is still unreachable.'), true);
    }
  } finally {
    isCheckingConnection = false;
    if (retryBtn) retryBtn.textContent = i18n.t('Retry now');
    if (emptyAction && $('#empty')?.classList.contains('offline')) {
      emptyAction.textContent = i18n.t('Retry Connection');
    }
  }
}

export function setupNetworkStatusListeners() {
  window.addEventListener('offline', () => {
    setServerOffline();
  });
  window.addEventListener('online', () => {
    checkConnection(false);
  });
}
