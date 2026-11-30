/**
 * The family app's share dialog: a link to a photograph or an album, loaded when first opened (app.js, openPage).
 */

import { api } from '../../api.js';
import * as i18n from '../../i18n.js';
import { state } from '../../store.js';
import { $ } from '../../ui.js';
import { registerDialog } from '../../dialogs.js';

/* -- Sharing ------------------------------------------------------------ */
let shareTargetItem = null;
let shareVersion = 0;
let dialog;

/** Bind the share dialog: once, when it is first opened. */
export function wire() {
  dialog = registerDialog($('#share-modal'), { escape: true, backdrop: true, initialFocus: '#share-expiry',
    onClose: () => { shareVersion++; shareTargetItem = null; } });
  $('#share-close')?.addEventListener('click', () => dialog.close());

  $('#share-options')?.addEventListener('submit', async event => {
    event.preventDefault();
    const button = $('#share-create-btn');
    if (!shareTargetItem || button.disabled) return;
    const target = shareTargetItem;
    const version = shareVersion;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    button.textContent = i18n.t('Creating…');
    setShareStatus(i18n.t('Creating…'));
    const expiry = Number($('#share-expiry').value || 30);
    const pwd = $('#share-password').value.trim() || null;
    const scope = target.type === 'album' ? 'album' : 'asset';
    try {
      const res = await api.createShare(scope, target.id, expiry, pwd);
      if (version !== shareVersion || shareTargetItem !== target || $('#share-modal').hidden) return;
      // In the Mac app the page comes through a helper on this computer; a link
      // to send has to name the server itself (installers/macos/viewer).
      const fullUrl = `${window.ninaivuLinkOrigin || window.location.origin}${res.share_url}`;
      $('#share-url-text').value = fullUrl;
      $('#share-link-result').hidden = false;
      $('#share-native-btn').hidden = !navigator.share
        || (navigator.canShare && !navigator.canShare({ url: fullUrl }));
      $('#share-options').hidden = true;
      $('#share-create-btn').hidden = true;
      $('#share-copy-btn').focus();
      setShareStatus(i18n.t('Share link generated!'));
    } catch (err) {
      if (version === shareVersion && !$('#share-modal').hidden) {
        setShareStatus(i18n.t('Could not create share link: {reason}', { reason: err.message }), true);
      }
    } finally {
      if (version === shareVersion) {
        button.disabled = false;
        button.removeAttribute('aria-busy');
        button.textContent = i18n.t('Generate Link');
      }
    }
  });

  $('#share-copy-btn')?.addEventListener('click', async () => {
    const input = $('#share-url-text');
    const version = shareVersion;
    try {
      if (!navigator.clipboard?.writeText) throw new Error(i18n.t('Clipboard unavailable'));
      await navigator.clipboard.writeText(input.value);
      if (version !== shareVersion) return;
      setShareStatus(i18n.t('Link copied to clipboard!'));
    } catch {
      if (version !== shareVersion) return;
      input.focus();
      input.select();
      setShareStatus(i18n.t('Could not copy automatically. Copy the selected link manually.'), true);
    }
  });

  $('#share-native-btn')?.addEventListener('click', async () => {
    const button = $('#share-native-btn');
    const url = $('#share-url-text').value;
    if (!url || button.disabled || !navigator.share) return;
    const version = shareVersion;
    button.disabled = true;
    button.setAttribute('aria-busy', 'true');
    try {
      // Call in the tap handler: awaiting other work first loses iOS activation.
      await navigator.share({ url, title: $('#share-title').textContent });
    } catch (error) {
      if (error.name !== 'AbortError' && version === shareVersion) {
        setShareStatus(i18n.t('Could not open sharing. Copy the link instead.'), true);
      }
    } finally {
      if (version === shareVersion) {
        button.disabled = false;
        button.removeAttribute('aria-busy');
      }
    }
  });
}

function setShareStatus(message = '', error = false) {
  const status = $('#share-status');
  status.textContent = message;
  status.hidden = !message;
  status.classList.toggle('error', error);
}

export function openShareModal(item) {
  if (!item) return;
  shareVersion++;
  shareTargetItem = item;
  $('#share-create-btn').disabled = false;
  $('#share-create-btn').removeAttribute('aria-busy');
  $('#share-create-btn').textContent = i18n.t('Generate Link');
  setShareStatus();
  $('#share-url-text').value = '';
  $('#share-native-btn').hidden = true;
  $('#share-native-btn').disabled = false;
  $('#share-native-btn').removeAttribute('aria-busy');
  $('#share-link-result').hidden = true;
  $('#share-options').hidden = false;
  $('#share-create-btn').hidden = false;
  $('#share-password').value = '';
  if (item?.type === 'album') {
    $('#share-title').textContent = i18n.t('Share album: {name}', { name: item.name });
  } else {
    $('#share-title').textContent = i18n.t('Share with Family & Friends');
  }
  // Share without strangers (api_share.py): said before the link is made.
  const blurNote = $('#share-blur-note');
  if (blurNote) blurNote.hidden = !state.status?.moments?.share_blur;
  dialog.open();
}
