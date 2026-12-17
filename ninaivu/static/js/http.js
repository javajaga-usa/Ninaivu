/**
 * Thin fetch layer with in-flight de-duplication and abortable searches.
 *
 * Hand-written; api.js (generated from the route manifest by tools/js_api.py)
 * adds one function per route on top of it and exports all of this too.
 */

import * as i18n from './i18n.js';

const inflight = new Map();

/* -- expired sessions ----------------------------------------------------
 *
 * A session can end while a tab is sitting open: it is reset, signed out from
 * elsewhere, or it simply reaches its thirty days. Every request after that
 * answers 401, and without this the page just showed failures until somebody
 * thought to reload. Instead the first 401 raises the sign-in screen the app
 * already has.
 *
 * Signing in is itself a 401 when the password is wrong, so anything under
 * /api/auth/ is exempt — otherwise one typo would be reported as an expired
 * session.
 */

const unauthorizedHandlers = new Set();
let sessionAlreadyLost = false;

/* -- guest browsing --------------------------------------------------------
 *
 * Bug: "Continue as a guest" signed itself out immediately. The guest picker
 * tile signs in as nobody on purpose (id 0, the anonymous viewer) so that
 * anything family-or-above-only — the People row, favouriting, and so on —
 * answers 401 "Sign in to do that." That is the server being honest, and the
 * calling code already expects it and degrades gracefully (loadPeople(), for
 * one, just shows an empty row). But every 401 anywhere also used to raise
 * the sign-in screen unconditionally, which is right for someone who really
 * was signed in and got logged out from under them, and wrong for someone
 * who was never signed in at all — a guest hits this on the very first
 * family-gated call the page happens to make, and got bounced straight back
 * to the picker they'd just left, looking exactly like an instant sign-out.
 *
 * The fix isn't to silence 401s (the server's distinction between "you're
 * not signed in" and "you don't have permission" is worth keeping); it's to
 * only treat one as a lost session when there was a session to lose.
 */
let viewerIsAnonymous = false;

/** Call whenever who's-viewing changes — real sign-in, guest, or sign-out. */
export function setAnonymousViewer(isAnonymous) {
  viewerIsAnonymous = !!isAnonymous;
}

const unreachableHandlers = new Set();

/** Called when a console request gets no answer from the server at all. */
export function onUnreachable(handler) {
  unreachableHandlers.add(handler);
  return () => unreachableHandlers.delete(handler);
}

export function onUnauthorized(handler) {
  unauthorizedHandlers.add(handler);
  return () => unauthorizedHandlers.delete(handler);
}

/** Call from any fetch helper that sees a 401. Safe to call repeatedly. */
export function reportUnauthorized(url = '') {
  if (String(url).includes('/api/auth/')) return false;
  if (viewerIsAnonymous) return false;      // expected for a guest; not a lost session
  if (sessionAlreadyLost) return true;      // one sign-in screen, not twelve
  sessionAlreadyLost = true;
  for (const handler of unauthorizedHandlers) {
    try {
      handler();
    } catch {
      /* a broken listener must not swallow the original error */
    }
  }
  return true;
}

/** Called once the viewer is back in, so a later expiry is noticed again. */
export function sessionRestored() {
  sessionAlreadyLost = false;
  forgetInflight();
}

/**
 * Let go of the questions still on their way. Somebody new is viewing (a
 * sign-in, a guest, the picker over an ended session): a question asked for
 * the last one, under the last one's cookie, must not be handed to the next as
 * its own answer — a 401, or the last person's list, in place of theirs.
 */
export function forgetInflight() {
  inflight.clear();
}

/* -- one transport, one way of failing -------------------------------------
 *
 * The family app's requests and the console's used to build their own errors,
 * each slightly differently: a body that was not JSON was "Unexpected
 * response" in one and a SyntaxError in the other, and neither kept the
 * server's stable reason. Both now fail through apiError(), so every caller
 * can read `error.status`, `error.reason` (a code from ninaivu/problems.py
 * that never changes with the wording or the language) and `error.data`,
 * and both tell a cancelled request apart with cancelled().
 */

/** The error for an answer that was not a success: the server's own sentence
 *  in the reader's language, its status, its stable reason and its body. */
export function apiError(response, data, url = '') {
  if (response.status === 401 && !data?.needs_password) reportUnauthorized(url);
  return Object.assign(new Error(i18n.fromServer(data, response.statusText)), {
    status: response.status,
    reason: data?.reason || reasonFor(response.status),
    data,
  });
}

/** The general reason for a status, for an answer that did not say one
 *  (a proxy's 502, an older server). The same list as ninaivu/problems.py. */
export function reasonFor(status) {
  return ({
    400: 'bad_request', 401: 'signed_out', 403: 'forbidden', 404: 'not_found',
    405: 'method_not_allowed', 409: 'conflict', 410: 'gone', 413: 'too_large',
    415: 'unsupported_type', 429: 'too_many_requests', 500: 'server_error',
    501: 'not_available_here', 502: 'unreachable', 503: 'unavailable',
  })[status] || (status >= 500 ? 'server_error' : 'bad_request');
}

/** True for a request that was called off (an AbortController, a newer
 *  search, the page going away): not a failure to show anybody. */
export function cancelled(error) {
  return error?.name === 'AbortError';
}

/** The body of *response* as JSON (null when empty), or an error that says
 *  the server answered with something else. */
async function readJson(response, url) {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    throw Object.assign(new Error(`Unexpected response from ${url}`), {
      // 'bad_response' is the browser's own: the server never sends it.
      status: response.status, reason: response.ok ? 'bad_response' : reasonFor(response.status),
      data: null,
    });
  }
}

async function request(url, options = {}) {
  // X-Requested-With says this came from a script, not a form. A multipart
  // body (a voice story) is what a cross-origin form can also send, so the
  // server will not take one without it; see _refuse_cross_origin_writes.
  const response = await fetch(url, {
    ...options,
    headers: { Accept: 'application/json', 'X-Requested-With': 'fetch', ...(options.headers || {}) },
  });
  const data = await readJson(response, url);
  // A 401 carrying `needs_password` is this request asking you to confirm
  // who you are before it does something irreversible — not a session that
  // has ended. Raising the sign-in screen for it put the gate on top of the
  // dialog doing the asking, and signed somebody out of their own gallery
  // for mistyping a password into a delete box (apiError keeps that rule).
  if (!response.ok) throw apiError(response, data, url);
  return data;
}

function post(url, body) {
  return request(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(body ?? {}),
  });
}

/** Collapses duplicate concurrent GETs to the same URL. */
function get(url, { signal } = {}) {
  if (signal) return request(url, { signal });
  if (inflight.has(url)) return inflight.get(url);
  const promise = request(url).finally(() => inflight.delete(url));
  inflight.set(url, promise);
  return promise;
}

/**
 * A route's URL with its query string: *query* is an object, or
 * URLSearchParams; a value that is undefined or null is left out.
 */
export function withQuery(url, query) {
  if (!query) return url;
  const params = query instanceof URLSearchParams ? query : new URLSearchParams();
  if (!(query instanceof URLSearchParams)) {
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue;
      if (Array.isArray(value)) value.forEach((v) => params.append(key, v));
      else params.set(key, value);
    }
  }
  const text = params.toString();
  return text ? `${url}${url.includes('?') ? '&' : '?'}${text}` : url;
}

/** The family app's request for one route (api.js `home`): a GET is asked
 *  once while it is on its way, as everywhere else in the family app. */
export function homeSend(method, url, { body, signal } = {}) {
  if (method === 'GET') return get(url, { signal });
  if (method === 'POST' && !signal) return post(url, body);
  return request(url, {
    method,
    signal,
    headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
}

/**
 * The console's request (port 3000), moved here from admin.js so its pages
 * and api.js `admin` share it. No de-duplication and no X-Requested-With:
 * exactly what the console has always sent.
 */
export async function consoleJson(url, options = {}) {
  let response;
  try {
    response = await fetch(url, {
      headers: {
        Accept: 'application/json',
        ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      },
      ...options,
      body: options.body ? JSON.stringify(options.body) : undefined,
    });
  } catch (error) {
    // Called off by the page itself: no answer was wanted, and the server is
    // not away. Only a request that got nothing raises the offline notice.
    if (cancelled(error)) throw error;
    // No answer at all: the server is stopped or unreachable. Said to the
    // console (admin.js), which shows its offline notice and waits for it.
    for (const handler of unreachableHandlers) {
      try { handler(); } catch { /* a broken listener must not hide this error */ }
    }
    throw error;
  }
  const data = await readJson(response, url);
  // The same rule as the family app's: a 401 with `needs_password` is a
  // confirmation, not an ended session (apiError).
  if (!response.ok) throw apiError(response, data, url);
  return data;
}

export function buildQuery(filters) {
  const params = new URLSearchParams();
  if (filters.q) params.set('q', filters.q);
  for (const kind of filters.kinds || []) params.append('kind', kind);
  if (filters.favorites) params.set('favorites', '1');
  if (filters.duplicates) params.set('duplicates', '1');
  if (filters.screens) params.set('screens', '1');
  if (filters.noScreens) params.set('no_screens', '1');
  if (filters.is_live) params.set('is_live', '1');
  if (filters.tag) params.set('tag', filters.tag);
  if (filters.folder) params.set('folder', filters.folder);
  if (filters.camera) params.set('camera', filters.camera);
  if (filters.person) params.set('person', String(filters.person));
  if (filters.occasion) params.set('occasion', String(filters.occasion));
  if (filters.album) params.set('album', String(filters.album));
  // Photographs taken near this one (the viewer's "Photos taken nearby").
  if (filters.near) params.set('near', String(filters.near));
  if (filters.from) params.set('from', filters.from);
  if (filters.to) params.set('to', filters.to);
  if (filters.minRating) params.set('min_rating', String(filters.minRating));
  if (filters.visibility) params.set('visibility', filters.visibility);
  if (filters.private) params.set('private', '1');
  if (filters.sort) params.set('sort', filters.sort);
  return params;
}

let scanProgressMissing = false;

export const api = {
  // Without the counts by default. They are the one part of the status that
  // grows with the library — 196,174 photographs and a cold cache made it
  // twenty-three seconds — and nothing on screen needs them to draw a
  // photograph. `counts()` fills them in afterwards.
  status: () => get('/api/status?stats=0'),
  counts: () => get('/api/status/stats'),
  // Everything running in the background, the scan among them. See
  // activity.js, which owns the fallback for a server older than this script.
  activity: () => get('/api/status/activity'),
  scanProgress: async () => {
    // Scripts update the moment they change on disk; the server only on a
    // restart. A page that has the new script and a server that does not yet
    // have this endpoint gets the scan from /api/status as before — the heavy
    // way, but a bar that moves rather than one that stops.
    if (!scanProgressMissing) {
      try {
        return await get('/api/status/scan');
      } catch (err) {
        if (err instanceof TypeError || (err.status && err.status !== 404)) throw err;
        scanProgressMissing = true;
      }
    }
    return (await get('/api/status'))?.scan ?? null;
  },
  people: () => get('/api/faces/people'),
  albums: () => get('/api/albums'),
  album: (id) => get(`/api/albums/${id}`),
  createAlbum: (name, ids = []) => post('/api/albums', { name, ids }),
  updateAlbum: (id, fields) => request(`/api/albums/${id}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(fields ?? {}),
  }),
  albumAdd: (id, ids) => post(`/api/albums/${id}/items`, { ids, remove: false }),
  albumRemove: (id, ids) => post(`/api/albums/${id}/items`, { ids, remove: true }),
  // "Only to me": keep these out of everybody else's view, or give them back.
  keepPrivate: (ids, keep = true) => post('/api/private', { ids, private: keep }),
  // Sent for screening (features/screening/routes.py).
  sendForScreening: (ids, note = '', sent = true) => post('/api/screening', { ids, note, sent }),
  deleteAlbum: (id) => request(`/api/albums/${id}`, { method: 'DELETE' }),
  // Photo books (static/js/books.js).
  bookOptions: () => request('/api/books/options'),
  bookIdeas: () => request('/api/books/ideas'),
  bookPick: (source, count) => post('/api/books/pick', { source, count }),
  bookBuild: (fields) => post('/api/books', fields),
  books: () => request('/api/books'),
  book: (id) => request(`/api/books/${id}`),
  bookCancel: (id) => post(`/api/books/${id}/cancel`),
  deleteBook: (id) => request(`/api/books/${id}`, { method: 'DELETE' }),
  // Memory films (static/js/films.js), while `memory_films` is switched on.
  filmOptions: () => get('/api/films/options'),
  filmPick: (source, count, style = 'film') => post('/api/films/pick', { source, count, style }),
  filmStoryboard: (fields) => post('/api/films/storyboard', fields),
  filmBuild: (fields) => post('/api/films', fields),
  films: () => request('/api/films'),
  film: (id) => request(`/api/films/${id}`),
  filmCancel: (id) => post(`/api/films/${id}/cancel`),
  deleteFilm: (id) => request(`/api/films/${id}`, { method: 'DELETE' }),
  filmSongAdd: (file) => {
    const form = new FormData();
    form.append('audio', file, file.name);
    return request('/api/films/music', { method: 'POST', body: form });
  },
  deleteFilmSong: (token) => request(`/api/films/music/${token}`, { method: 'DELETE' }),
  segments: (filters, signal, { limit, offset = 0 } = {}) => {
    const params = buildQuery(filters);
    if (limit) params.set('limit', String(limit));
    if (offset) params.set('offset', String(offset));
    return get(`/api/segments?${params}`, { signal });
  },
  assets: (filters, { limit = 200, offset = 0 } = {}) => {
    const params = buildQuery(filters);
    params.set('limit', String(limit));
    params.set('offset', String(offset));
    return get(`/api/assets?${params}`);
  },
  byIds: (ids) => get(`/api/assets?ids=${ids.join(',')}`),
  asset: (id) => get(`/api/asset/${id}`),
  // Voice stories (stories.js). The recording goes as multipart, so the
  // browser writes its own Content-Type.
  stories: (id) => request(`/api/asset/${id}/stories`),
  // Talk about this photo (static/js/talk.js).
  talkStatus: (id) => request(`/api/asset/${id}/talk`),
  talk: (id, question, turns) => post(`/api/asset/${id}/talk`, { question, turns }),
  addStory: (id, form) => request(`/api/asset/${id}/stories`, { method: 'POST', body: form }),
  deleteStory: (id) => request(`/api/stories/${id}`, { method: 'DELETE' }),
  update: (id, fields) => post(`/api/asset/${id}`, fields),
  bulk: (ids, fields) => post('/api/assets/bulk', { ids, ...fields }),
  // The password goes with every call, never remembered between them.
  deleteItems: (ids, password) => post('/api/delete', { ids, password }),
  rotate: (id, rotation) => post(`/api/asset/${id}/rotate`, { rotation }),
  // Turns the files themselves, not just Ninaivu's view of them. Admin only,
  // and the password goes with it as it does with deleting.
  rotateFiles: (ids, rotation, password) => post('/api/rotate', { ids, rotation, password }),
  facets: () => get('/api/facets'),
  duplicates: () => get('/api/duplicates'),
  occasions: () => get('/api/occasions'),
  similar: (id) => get(`/api/similar/${id}`),
  suggest: (q) => get(`/api/suggest?q=${encodeURIComponent(q)}`),
  browse: (path) => get(`/api/library/browse?path=${encodeURIComponent(path || '')}`),
  setRoot: (path, full = false) => post('/api/library/root', { path, full }),
  rescan: (full = false) => post('/api/scan', { full }),
  settings: (fields) => post('/api/settings', fields),
  memories: (month, day) => {
    const params = new URLSearchParams();
    if (month) params.set('month', month);
    if (day) params.set('day', day);
    const qs = params.toString();
    return get(`/api/memories/on-this-day${qs ? '?' + qs : ''}`);
  },
  geoPoints: (bounds = {}) => {
    const qs = new URLSearchParams(bounds).toString();
    return get(`/api/geo/points${qs ? '?' + qs : ''}`);
  },
  // The map (storage/geo.py): groups on screen, the places, a group's or a
  // place's photographs, and a year's route.
  geoClusters: (query) => get(`/api/geo/clusters?${new URLSearchParams(query)}`),
  geoPlaces: (query = {}) => get(`/api/geo/places?${new URLSearchParams(query)}`),
  geoPhotos: (query) => get(`/api/geo/photos?${new URLSearchParams(query)}`),
  geoTrail: (query) => get(`/api/geo/trail?${new URLSearchParams(query)}`),
  shares: () => get('/api/shares'),
  createShare: (scope, targetId, expiresInDays, password) =>
    post('/api/shares', { scope, target_id: targetId, expires_in_days: expiresInDays, password }),
  deleteShare: (token) => request(`/api/shares/${token}`, { method: 'DELETE' }),
  peopleClusters: () => get('/api/faces/clusters'),
  savePersonCluster: (name, avatarAssetId) =>
    post('/api/faces/clusters', { name, avatar_asset_id: avatarAssetId }),
};

/**
 * A thumbnail URL, with the version that makes caching safe.
 *
 * Thumbnails come back `immutable` with a year's lifetime, so a browser that
 * has one will never ask again — which is right until a rotation rewrites the
 * file underneath it. Passing the asset's `thumb_v` means a rewritten
 * thumbnail is a different URL, and the old one can stay cached for ever
 * exactly as intended.
 */
export function thumbUrl(id, size, version) {
  const v = version ? `&v=${version}` : '';
  return `/api/thumb/${id}?s=${size}${v}`;
}

function safeParse(text) {
  try { return JSON.parse(text); } catch { return null; }
}

/** Subscribes to scan progress over SSE, falling back to polling. */
export function subscribeProgress(onMessage) {
  let source = null;
  let retry = null;
  let poll = null;

  // Not every browser has server-sent events, and a privacy extension or a
  // corporate proxy can take them away from one that does. Falling back to
  // polling costs a request every two seconds and keeps the progress bar
  // honest; throwing here used to take the whole page down with it, because
  // this runs inside the console's start-up and nothing above it caught.
  const startPolling = () => {
    if (poll) return;
    const ask = async () => {
      // Nobody is looking; the next tick after they come back catches up.
      if (typeof document !== 'undefined' && document.hidden) return;
      try {
        // The counters alone. /api/status counts the whole library, which
        // every two seconds during a scan is real work for the database.
        const scan = await api.scanProgress();
        if (scan) onMessage(scan);
      } catch { /* a dropped poll is not worth reporting */ }
    };
    ask();
    poll = setInterval(ask, 2000);
  };

  let failures = 0;

  const connect = () => {
    if (typeof EventSource === 'undefined') {
      startPolling();
      return;
    }
    source = new EventSource('/api/events');
    source.onmessage = (event) => {
      failures = 0;
      onMessage(safeParse(event.data));
    };
    source.onerror = () => {
      source.close();
      source = null;
      clearTimeout(retry);
      failures += 1;
      // A stream that keeps failing is not a network blip, it is a stream
      // that is not there. On the family port the progress endpoint is an
      // admin route and so genuinely 404s, which used to leave this retrying
      // every four seconds for ever while the progress bar never appeared at
      // all. Two attempts, then poll — which that port does allow.
      if (failures >= 2) startPolling();
      else retry = setTimeout(connect, 4000);
    };
  };

  connect();
  return () => {
    clearTimeout(retry);
    clearInterval(poll);
    poll = null;
    source?.close();
  };
}


// Scan phases measured in items (done, total) rather than files walked.
// When tag_total is present, these provide the human-readable progress line.
export const SCAN_COUNTS = {
  tagging: (done, total) => `Analysing ${done} / ${total}`,
  videos: (done, total) => `Describing ${done} / ${total} videos`,
  naming: (done, total) => `Naming places in ${done} / ${total}`,
  reading: (done, total) => `Reading text in ${done} / ${total}`,
  faces: (done, total) => `Looking for faces in ${done} / ${total}`,
  covers: (done, total) => `Drawing pictures for ${done} / ${total} sound files`,
};

// How long is left, in the words somebody would use out loud. Rounded hard on
// purpose: a pass measured over thousands of items is not accurate to the
// minute, and "about 14 hours" is the answer people are actually asking for —
// whether to leave the machine on tonight.
export function timeLeft(seconds) {
  if (!seconds || seconds < 0) return '';
  if (seconds < 90) return 'nearly done';
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `about ${minutes} minutes left`;
  const hours = seconds / 3600;
  if (hours < 2) return 'about an hour and a half left';
  if (hours < 36) return `about ${Math.round(hours)} hours left`;
  return `about ${Math.round(hours / 24)} days left`;
}

