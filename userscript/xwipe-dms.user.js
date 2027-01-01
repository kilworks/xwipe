// ==UserScript==
// @name         XWipe: empty X Chat
// @name:fr      XWipe : vider X Chat
// @namespace    https://github.com/kilworks/xwipe
// @version      1.0.0
// @description  Every hour, deletes your one-to-one X Chat conversations, for you only. Off until you set your account.
// @description:fr  Toutes les heures, supprime tes conversations X Chat à deux, de ton côté seulement. Éteint tant que ton compte n'est pas réglé.
// @match        https://x.com/*
// @noframes
// @run-at       document-idle
// @grant        GM_getValue
// @grant        GM_setValue
// @grant        GM_registerMenuCommand
// ==/UserScript==

/*
 * XWipe is proprietary, see LICENSE. The page helpers (shadow root queries, synthetic mouse
 * events, list scrolling, conversation menu) are adapted from x-dm-bulk-delete,
 * https://github.com/LLLn-J/x-dm-bulk-delete, under this license:
 *
 * MIT License
 *
 * Copyright (c) 2026 Xuan Hu
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */
(() => {
  'use strict';

  const EVERY = 60 * 60 * 1000;
  const IDLE = 2 * 60 * 1000; // no key, click or wheel in the page for this long before acting
  const PAUSE = 800;
  const MAX_FAILURES = 3; // in a row

  // Exact texts of X's own client, English and French. Any other language: nothing is clicked.
  const DELETE = ['delete conversation', 'supprimer la conversation'];
  const CONFIRM = ['confirm', 'confirmer', 'delete', 'supprimer'];
  const CANCEL = ['cancel', 'annuler'];
  const OTHERS_KEEP = [
    'other people in the conversation will still be able to see it',
    'les autres personnes de la conversation pourront toujours la voir',
  ];
  // X shows the same sentence when leaving a group.
  const FORBIDDEN = /leave conversation|quitter la conversation|for (all|everyone)|pour (tous|tout le monde)/;

  const ITEM = 'dm-conversation-item-';
  const fr = /^fr/i.test(navigator.language);

  class Interrupted extends Error {} // try again once the page is idle
  class Unsafe extends Error {} // switch off until the user turns it back on

  // ------------------------------------------------------------- page helpers

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // X Chat lives in nested open shadow roots, menus and dialogs included.
  function roots() {
    const found = [document];
    for (const root of found) {
      for (const el of root.querySelectorAll('*')) if (el.shadowRoot) found.push(el.shadowRoot);
    }
    return found;
  }
  const queryAll = (selector) => roots().flatMap((root) => [...root.querySelectorAll(selector)]);

  // Woken by page changes too: browsers slow timers down to one a minute in a background tab.
  function changed(ms) {
    return new Promise((resolve) => {
      const done = () => {
        clearTimeout(timer);
        observer.disconnect();
        resolve();
      };
      const observer = new MutationObserver(done);
      const timer = setTimeout(done, ms);
      const attributeFilter = ['data-state', 'data-open', 'data-closed', 'data-testid'];
      for (const root of roots()) observer.observe(root, { childList: true, subtree: true, attributeFilter });
    });
  }

  async function waitFor(fn, timeout) {
    const end = performance.now() + timeout;
    for (;;) {
      const value = fn();
      if (value) return value;
      if (performance.now() >= end) return null;
      await changed(250);
    }
  }

  const isShown = (el) =>
    el.isConnected && el.getClientRects().length > 0 && getComputedStyle(el).visibility !== 'hidden';
  const normal = (text) => text.replace(/\s+/g, ' ').trim().toLowerCase();
  const isLabel = (el, labels) => labels.includes(normal(el.textContent).replace(/[\s.…?]+$/, ''));

  // No `view` in the event: Tampermonkey's sandboxed window is refused there.
  function fire(el, type, button = 0, buttons = 0) {
    const r = el.getBoundingClientRect();
    const init = {
      bubbles: true, cancelable: true, composed: true, button, buttons,
      clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
    };
    el.dispatchEvent(type.startsWith('pointer')
      ? new PointerEvent(type, { ...init, pointerId: 1, pointerType: 'mouse', isPrimary: true })
      : new MouseEvent(type, init));
  }

  function click(el) {
    for (const type of ['pointerover', 'mouseover', 'pointermove', 'mousemove', 'click']) fire(el, type);
  }

  function rightClick(el) {
    fire(el, 'pointerdown', 2, 2);
    fire(el, 'mousedown', 2, 2);
    fire(el, 'pointerup', 2);
    fire(el, 'mouseup', 2);
    fire(el, 'contextmenu', 2);
  }

  const isOpen = (el) =>
    isShown(el) && el.getAttribute('data-state') !== 'closed' && !el.hasAttribute('data-closed');
  const openMenus = () => queryAll('[role="menu"]').filter(isOpen);
  const openDialogs = () => queryAll('[role="dialog"], [role="alertdialog"]').filter(isOpen);

  // Only ever called on popups this script opened: a run does not start when one is already there.
  async function dismiss() {
    for (let i = 0; i < 4 && (openMenus().length || openDialogs().length); i++) {
      const cancel = openDialogs().flatMap((d) => [...d.querySelectorAll('button')])
        .find((b) => isShown(b) && isLabel(b, CANCEL));
      if (cancel) click(cancel);
      else {
        const target = openDialogs()[0] || openMenus()[0];
        target.dispatchEvent(new KeyboardEvent('keydown', {
          key: 'Escape', code: 'Escape', bubbles: true, cancelable: true, composed: true,
        }));
      }
      await waitFor(() => !openMenus().length && !openDialogs().length, 400);
    }
  }

  // ------------------------------------------------------- do not disturb

  let lastInput = Date.now();
  for (const type of ['keydown', 'pointerdown', 'wheel']) {
    addEventListener(type, (e) => { if (e.isTrusted) lastInput = Date.now(); }, { capture: true, passive: true });
  }

  function isTyping() {
    let el = document.activeElement;
    while (el?.shadowRoot?.activeElement) el = el.shadowRoot.activeElement;
    return !!el && (el.isContentEditable || el.matches('input, textarea'));
  }

  const isInbox = () =>
    /^\/i\/chat\/?$/.test(location.pathname) && !queryAll(`[data-testid^="${ITEM}"][data-selected="true"]`).length;
  const isFree = () => isInbox() && !isTyping() && Date.now() - lastInput >= IDLE;

  // --------------------------------------------------------------- the list

  const scroller = () => queryAll('[data-testid="dm-conversation-scroller"]').find(isShown);
  const isEmptyInbox = () => !!queryAll('[data-testid="dm-empty-inbox"]').find(isShown);
  const rows = () => queryAll(`[data-testid^="${ITEM}"]`);
  const idOf = (row) => row.getAttribute('data-testid').slice(ITEM.length);
  const find = (id) => rows().find((row) => idOf(row) === id);

  function scrollTo(list, top) {
    list.scrollTop = top;
    list.dispatchEvent(new Event('scroll')); // a background tab does not send it by itself
  }

  /** Every id of the virtual list, top to bottom. Leaves the list where it was. */
  async function readList(check) {
    const list = scroller();
    if (!list && isEmptyInbox()) return [];
    if (!list) throw new Interrupted('no list');
    const start = list.scrollTop;
    const ids = new Set();
    scrollTo(list, 0);
    for (let still = 0; still < 4;) {
      await sleep(400);
      check();
      const known = ids.size;
      for (const row of rows()) ids.add(idOf(row));
      const before = list.scrollTop;
      scrollTo(list, before + list.clientHeight * 0.8);
      still = list.scrollTop > before + 1 || ids.size > known ? 0 : still + 1;
    }
    scrollTo(list, start);
    return [...ids];
  }

  async function locate(id) {
    const list = scroller();
    if (!list) return null;
    for (const direction of [0, -1, 1]) {
      for (;;) {
        if (find(id)) return find(id);
        const before = list.scrollTop;
        scrollTo(list, before + direction * list.clientHeight * 0.8);
        if (Math.abs(list.scrollTop - before) < 2) break;
        await sleep(300);
      }
    }
    return null;
  }

  // ------------------------------------------------------------- the account

  /** The two members of a one-to-one conversation, the same one twice for a note to self. */
  function members(id) {
    const m = /^(\d+)[:-](\d+)$/.exec(id);
    return m && [m[1], m[2]];
  }

  /** The account whose inbox this is: two different conversations only share their owner. */
  function ownerOf(ids) {
    const pairs = ids.map(members).filter(Boolean);
    const self = pairs.find(([a, b]) => a === b);
    const shared = self
      ? [self[0]]
      : [...new Set(pairs.flat())].filter((who) => pairs.every((p) => p.includes(who)));
    return shared.length === 1 && pairs.every((p) => p.includes(shared[0])) ? shared[0] : null;
  }

  // --------------------------------------------------------------- deletion

  async function remove(id, check) {
    if (!(await locate(id))) return false;
    find(id)?.scrollIntoView({ block: 'nearest' });
    await sleep(150);
    check();
    const row = find(id);
    if (!row) return false;
    try {
      rightClick(row.querySelector('a') || row);
      const menu = await waitFor(() => openMenus()[0], 2000);
      if (!menu) return false;
      // X adds the conversation actions a moment after the menu opens.
      const action = await waitFor(
        () => [...menu.querySelectorAll('[role="menuitem"]')].find((i) => isShown(i) && isLabel(i, DELETE)), 3000);
      if (!action) return false;
      check();
      click(action);
      const dialog = await waitFor(() => openDialogs()[0], 3000);
      if (!dialog) return false;
      const safe = await waitFor(() => OTHERS_KEEP.some((s) => normal(dialog.textContent).includes(s)), 1000);
      const buttons = [...dialog.querySelectorAll('button')].filter((b) => isShown(b) && isLabel(b, CONFIRM));
      if (!safe || FORBIDDEN.test(normal(dialog.textContent)) || buttons.length !== 1
          || dialog.querySelector('input, [role="checkbox"], [role="switch"], [role="radio"]')) {
        throw new Unsafe('unexpected confirmation');
      }
      check();
      click(buttons[0]);
      return !!(await waitFor(() => (scroller() || isEmptyInbox()) && !find(id), 8000));
    } finally {
      await dismiss();
    }
  }

  // ------------------------------------------------------------------- runs

  const account = () => GM_getValue('account', '');
  const isOn = () => GM_getValue('on', false) && !!account();

  async function run() {
    const started = Date.now();
    const expected = account();
    const check = () => {
      if (!isOn() || account() !== expected) throw new Interrupted('stopped');
      if (lastInput >= started || !isInbox() || isTyping()) throw new Interrupted('page in use');
    };
    const ids = await readList(check);
    const todo = ids.filter((id) => {
      const pair = members(id);
      return pair && pair[0] !== pair[1];
    });
    if (!todo.length) return { deleted: 0, left: 0 };
    const owner = ownerOf(ids);
    if (owner !== expected) return { deleted: 0, left: todo.length, note: owner ? 'other account' : 'account not proven' };

    let failures = 0;
    for (const id of todo) {
      check();
      failures = (await remove(id, check)) ? 0 : failures + 1;
      if (failures === MAX_FAILURES) break;
      await sleep(PAUSE * (0.85 + Math.random() * 0.4));
    }
    // A row that vanished proves little: read the whole list again.
    const after = new Set(await readList(check));
    const left = todo.filter((id) => after.has(id)).length;
    return { deleted: todo.length - left, left };
  }

  async function tick() {
    const since = Date.now() - GM_getValue('last', { at: 0 }).at;
    if (!isOn() || (since >= 0 && since < EVERY) || !isFree() || !scroller()) return;
    if (openMenus().length || openDialogs().length) return;
    let result;
    try {
      result = await run();
    } catch (error) {
      if (error instanceof Interrupted) return;
      if (error instanceof Unsafe) GM_setValue('on', false);
      result = { note: error instanceof Unsafe ? error.message : 'error' };
    }
    GM_setValue('last', { at: Date.now(), ...result });
    console.info('[xwipe]', JSON.stringify(result)); // counts only
    showMenu();
  }

  // One tab at a time.
  const guardedTick = () =>
    navigator.locks.request('xwipe-dms', { ifAvailable: true }, (lock) => (lock ? tick() : null));

  // ------------------------------------------------------------ Tampermonkey menu

  function showMenu() {
    const last = GM_getValue('last', null);
    const state = isOn() ? (fr ? 'Allumé, cliquer pour arrêter' : 'On, click to stop') : (fr ? 'Éteint, cliquer pour allumer' : 'Off, click to turn on');
    const count = last ? ` (${last.note || `${last.deleted} ${fr ? 'supprimées' : 'deleted'}, ${last.left} ${fr ? 'restantes' : 'left'}`})` : '';
    GM_registerMenuCommand(state + count, () => {
      if (isOn()) GM_setValue('on', false);
      else if (account()) GM_setValue('on', true);
      else chooseAccount();
      showMenu();
    }, { id: 'state' });
    GM_registerMenuCommand(fr ? 'Choisir le compte' : 'Choose the account', () => {
      chooseAccount();
      showMenu();
    }, { id: 'account' });
  }

  function chooseAccount() {
    const shown = account() || ownerOf(rows().map(idOf)) || '';
    const answer = prompt(fr
      ? 'Identifiant numérique du compte X à vider toutes les heures (vide = éteindre) :'
      : 'Numeric id of the X account to empty every hour (blank = off):', shown);
    if (answer === null) return;
    const id = answer.trim();
    GM_setValue('account', /^\d+$/.test(id) ? id : '');
    GM_setValue('on', /^\d+$/.test(id));
  }

  showMenu();
  setInterval(guardedTick, 60 * 1000);
})();
