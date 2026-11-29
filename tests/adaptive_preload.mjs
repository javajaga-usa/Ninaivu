import assert from 'node:assert/strict';
import {
  AdaptivePreloader,
  DONE_LIMIT,
  FAR_MS,
  NEAR_MS,
  connectionProfile,
  forgetThumbWaits,
  fromLink,
  linkWait,
  linkFar,
  linkNear,
  noteThumbWait,
  thumbWaitMs,
  interleaveDirectional,
  predictionMs,
} from '../ninaivu/static/js/preload-policy.js';

function check(name, fn) {
  try {
    fn();
    console.log(`ok - ${name}`);
  } catch (error) {
    console.error(`not ok - ${name}`);
    throw error;
  }
}

check('desktop gets a deep but bounded settle preload', () => {
  const p = connectionProfile({ connection: {}, deviceMemory: 8, touch: false });
  assert.equal(p.aheadScreens, 8);
  assert.equal(p.behindScreens, 3);
  assert.equal(p.concurrency, 3);
});

check('touch devices spend less memory and bandwidth', () => {
  const p = connectionProfile({ connection: {}, deviceMemory: 8, touch: true });
  assert.equal(p.aheadScreens, 5);
  assert.equal(p.behindScreens, 2);
  assert.equal(p.concurrency, 2);
});

check('data saver and 2G collapse speculative preload', () => {
  for (const connection of [{ saveData: true }, { effectiveType: '2g' }, { effectiveType: 'slow-2g' }]) {
    const p = connectionProfile({ connection, deviceMemory: 8, touch: false });
    assert.equal(p.lean, true);
    assert.equal(p.aheadScreens, 1.5);
    assert.equal(p.behindScreens, 0);
    assert.equal(p.concurrency, 1);
  }
});

check('low-memory devices reduce the preload budget', () => {
  const p = connectionProfile({ connection: {}, deviceMemory: 2, touch: false });
  assert.ok(p.aheadScreens < 8);
  assert.ok(p.behindScreens < 3);
  assert.ok(p.concurrency <= 2);
});

check('prediction shrinks as scrolling accelerates and stops on a fling', () => {
  assert.equal(predictionMs(0.2), 1400);
  assert.equal(predictionMs(1), 900);
  assert.equal(predictionMs(2), 600);
  assert.equal(predictionMs(4), 450);
  assert.equal(predictionMs(5), 0);
});

check('directional queue keeps the 2 ahead : 1 behind bias', () => {
  const result = interleaveDirectional(['a1', 'a2', 'a3', 'a4'], ['b1', 'b2']);
  assert.deepEqual(result, ['a1', 'a2', 'b1', 'a3', 'a4', 'b2']);
});

check('the finished list stays bounded however recent its pictures are', () => {
  const preloader = new AdaptivePreloader({ profile: () => ({}) });
  const now = performance.now();
  for (let i = 0; i < DONE_LIMIT + 500; i += 1) preloader.done.set(`/api/thumb/${i}`, now);
  preloader.clearOldDone();
  assert.ok(preloader.done.size <= 3500, `kept ${preloader.done.size}`);
  // The newest are the ones kept.
  assert.ok(preloader.done.has(`/api/thumb/${DONE_LIMIT + 499}`));
  assert.ok(!preloader.done.has('/api/thumb/0'));
});

check('the link is not known until a few thumbnails have come', () => {
  forgetThumbWaits();
  assert.equal(thumbWaitMs(), null);
  for (let i = 0; i < 5; i += 1) noteThumbWait(400);
  assert.equal(thumbWaitMs(), null);
  assert.equal(linkFar(), false);
  assert.equal(linkNear(), false);
});

check('thumbnails a third of a second each come from far away', () => {
  forgetThumbWaits();
  for (let i = 0; i < 10; i += 1) noteThumbWait(300 + i * 10);
  assert.ok(thumbWaitMs() >= FAR_MS);
  assert.equal(linkFar(), true);
  assert.equal(linkNear(), false);
});

check('the house Wi-Fi is close by, and the browser\'s own copies do not count', () => {
  forgetThumbWaits();
  for (let i = 0; i < 10; i += 1) noteThumbWait(30);
  // A copy the browser had answers in a millisecond or two: not the link.
  for (let i = 0; i < 50; i += 1) noteThumbWait(1);
  assert.equal(thumbWaitMs(), 30);
  assert.ok(thumbWaitMs() < NEAR_MS);
  assert.equal(linkNear(), true);
  assert.equal(linkFar(), false);
});

check('only the last few thumbnails count: coming home is noticed', () => {
  forgetThumbWaits();
  for (let i = 0; i < 30; i += 1) noteThumbWait(500);
  assert.equal(linkFar(), true);
  for (let i = 0; i < 30; i += 1) noteThumbWait(25);
  assert.equal(linkFar(), false);
  assert.equal(linkNear(), true);
  forgetThumbWaits();
});

check('only requests that went over the link say how far it is', () => {
  // From the browser's own copy: nothing transferred.
  assert.equal(fromLink({ responseStart: 12, transferSize: 0, decodedBodySize: 9000 }), false);
  // Called off before any answer.
  assert.equal(fromLink({ responseStart: 0, transferSize: 0 }), false);
  // Over the link, and a revalidation (its headers only).
  assert.equal(fromLink({ responseStart: 340, transferSize: 9300 }), true);
  assert.equal(fromLink({ responseStart: 320, transferSize: 280 }), true);
  // A browser that does not say what it transferred: counted.
  assert.equal(fromLink({ responseStart: 330 }), true);
});

check('the wait is the link\'s, not the queue\'s in the browser', () => {
  // Queued 600 ms for a connection, then 25 ms there and back: close by.
  assert.equal(linkWait({ startTime: 0, requestStart: 600, responseStart: 625, duration: 640 }), 25);
  // No request timing given: the whole of it.
  assert.equal(linkWait({ startTime: 0, requestStart: 0, responseStart: 0, duration: 380 }), 380);
});
