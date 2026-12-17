/**
 * The gallery grid's input: a click, a double click, a long press, a mouse
 * resting on a live photo, picking with Shift and Ctrl, and the keyboard's
 * cursor (6.0, from grid-base.js). Methods of Grid, installed on it by
 * grid-base.js; ``this`` is the grid.
 */

import { mayAutoplay } from './live.js';

/** How long a mouse rests on a live photo before it plays. */
export const LIVE_HOVER_MS = 280;

/** How long a finger rests on a tile before it is picked (wireLongPress). */
const LONG_PRESS_MS = 450;

/** Grid's methods for what a person does to it (put on Grid.prototype). */
export const inputMethods = {
  /**
   * A finger held on a tile picks it, as in a phone's photo app; taps then
   * add and take away until the bar's cross ends it. A phone has no hover to
   * bring up the tick, so before this the only way in was a section's
   * "Select all" — which, over a search's one "Best matches" section, picked
   * every result at once.
   */
  wireLongPress() {
    this.press = null;            // { timer, x, y } while a finger rests
    this.pressed = false;         // the hold picked a tile; swallow its click
    const cancel = () => {
      if (this.press) clearTimeout(this.press.timer);
      this.press = null;
    };
    this.container.addEventListener('pointerdown', (event) => {
      cancel();
      this.pressed = false;
      if (event.pointerType === 'mouse' || event.target.closest('.pick')) return;
      const node = event.target.closest('.cell');
      if (!node) return;
      this.press = {
        x: event.clientX,
        y: event.clientY,
        timer: setTimeout(() => {
          this.press = null;
          this.pressTile(node);
        }, LONG_PRESS_MS),
      };
    });
    this.container.addEventListener('pointermove', (event) => {
      if (!this.press) return;
      // A finger that travels is scrolling, not holding.
      if (Math.abs(event.clientX - this.press.x) + Math.abs(event.clientY - this.press.y) > 10) cancel();
    });
    for (const kind of ['pointerup', 'pointercancel', 'pointerleave']) {
      this.container.addEventListener(kind, cancel);
    }
    // The hold that picked a tile is not also a request for the browser's
    // "Save image" menu.
    this.container.addEventListener('contextmenu', (event) => {
      if (this.pressed || this.press) event.preventDefault();
    });
  },

  pressTile(node) {
    if (!node.isConnected || !node.dataset.id) return;
    const id = Number(node.dataset.id);
    this.pressed = true;
    this.rangeBase = null;
    this.cursor = Number(node.dataset.n);
    this.lastAnchor = this.cursor;
    this.selection.add(id);
    this.emitSelection();
    this.render();
    navigator.vibrate?.(12);
  },

  /** The mouse moved: tiles answer it again, and a live photo under it plays. */
  hoverBack(node) {
    if (this.scrolling || !this.container.classList.contains('no-hover')) return;
    this.container.classList.remove('no-hover');
    clearTimeout(this.liveTimer);
    if (node?.classList.contains('is-live') && mayAutoplay()) {
      this.liveTimer = setTimeout(() => this.peekLive(node), LIVE_HOVER_MS);
    }
  },

  onClick(event, isDouble = false) {
    // The finger that held a tile until it was picked lifts as a click.
    if (this.pressed) {
      this.pressed = false;
      if (event.target.closest('.cell')) return;
    }
    const sectionButton = event.target.closest('[data-select-section]');
    if (sectionButton) {
      const head = sectionButton.parentElement;
      const key = head.dataset.head;
      const ids = (this.segments.find((s) => s.key === key)?.items || [])
        .map((item) => item[0]);
      const allSelected = ids.every((id) => this.selection.has(id));
      ids.forEach((id) => (allSelected ? this.selection.delete(id) : this.selection.add(id)));
      this.emitSelection();
      this.render();
      return;
    }

    const node = event.target.closest('.cell');
    if (!node) return;
    const id = Number(node.dataset.id);
    const index = Number(node.dataset.n);
    this.cursor = index;

    const viaPick = !!event.target.closest('.pick');
    const additive = event.metaKey || event.ctrlKey || viaPick;
    const ranged = event.shiftKey;

    if (ranged && this.lastAnchor >= 0) {
      // Shift-click and Shift+Arrow are the same gesture with different
      // hardware, so they share one run: clicking further out extends the
      // range, clicking back inside it shrinks it again.
      if (this.rangeBase === null) this.rangeBase = new Set(this.selection);
      this.applyRange();
      this.render();
      return;
    }

    this.rangeBase = null;

    if (additive || this.selecting) {
      if (this.selection.has(id)) this.selection.delete(id);
      else this.selection.add(id);
      this.lastAnchor = index;
      this.emitSelection();
      this.render();
      return;
    }

    this.lastAnchor = index;

    if (!isDouble) {
      this.dispatchEvent(new CustomEvent('open', { detail: { id, index } }));
    }
  },

  emitSelection() {
    this.selecting = this.selection.size > 0;
    this.container.classList.toggle('selecting', this.selecting);
    this.dispatchEvent(new CustomEvent('selection', {
      detail: { ids: [...this.selection] },
    }));
  },

  clearSelection() {
    this.selection.clear();
    this.rangeBase = null;
    this.emitSelection();
    this.render();
  },

  selectAll() {
    for (const cell of this.layout.cells) this.selection.add(cell.id);
    this.rangeBase = null;
    this.emitSelection();
    this.render();
  },

  /** Selection = what was there before this run, plus anchor…cursor. */
  applyRange() {
    const base = this.rangeBase || new Set();
    const [from, to] = [this.lastAnchor, this.cursor].sort((a, b) => a - b);
    this.selection.clear();
    for (const id of base) this.selection.add(id);
    for (let i = from; i <= to; i++) {
      const cell = this.layout.cells[i];
      if (cell) this.selection.add(cell.id);
    }
    this.emitSelection();
  },

  /**
   * Move the keyboard cursor, and with Shift held, take the selection with it.
   *
   * The behaviour people already know from Explorer and Photos: Shift fixes an
   * anchor where the cursor was, and every Shift+Arrow after that selects the
   * run between the anchor and wherever the cursor has reached. Coming back
   * towards the anchor gives items up again — which is why the run remembers
   * what was selected before it started, rather than only ever adding.
   *
   * Up and down are worked out from where the tiles actually are, not from a
   * column count, because the justified and masonry layouts do not have one.
   */
  moveCursor(direction, { extend = false } = {}) {
    const cells = this.layout.cells;
    if (!cells.length) return;
    if (extend) {
      if (this.rangeBase === null) {
        this.lastAnchor = this.cursor < 0 ? 0 : this.cursor;
        this.rangeBase = new Set(this.selection);
      }
    } else {
      // A plain arrow ends the run but keeps what it selected: the next Shift
      // press starts a fresh range from here, as it does everywhere else.
      this.rangeBase = null;
      this.lastAnchor = this.cursor;
    }
    if (direction === 'first') {
      this.cursor = 0;
    } else if (direction === 'last') {
      this.cursor = cells.length - 1;
    } else if (this.cursor < 0) {
      this.cursor = 0;
    } else if (direction === 'next') {
      this.cursor = Math.min(cells.length - 1, this.cursor + 1);
    } else if (direction === 'prev') {
      this.cursor = Math.max(0, this.cursor - 1);
    } else {
      const current = cells[this.cursor];
      const wantY = direction === 'down' ? current.y + current.h + 1 : current.y - 1;
      let best = this.cursor;
      let bestScore = Infinity;
      for (let i = 0; i < cells.length; i++) {
        const cell = cells[i];
        if (direction === 'down' ? cell.y < wantY : cell.y + cell.h > wantY + 1) continue;
        const score = Math.abs(cell.x - current.x) + Math.abs(cell.y - wantY) * 2;
        if (score < bestScore) {
          bestScore = score;
          best = i;
        }
      }
      this.cursor = best;
    }
    if (extend) this.applyRange();
    this.scrollToIndex(this.cursor);
    this.render();
  },
};
