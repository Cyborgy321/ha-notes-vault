/*
 * Resizing, moving and deleting the pictures in a note, without touching the text
 * that stands for them: `![[name.png|300]]` is a picture 300 pixels wide. A picture
 * is selected when the selection is exactly its text, so the keyboard, copying and
 * undo all treat it as one letter.
 */

import { invertedEffects, isolateHistory } from "@codemirror/commands";
import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { Prec, StateEffect } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";
import { isCode, isPicture, pictureWidth } from "./images.js";
import { difference, tableEdit } from "./table.js";

/** The widths of the buttons. Without one a picture is as wide as it is, if it fits. */
const WIDTHS = { small: 200, medium: 400, full: 0 };
const NARROWEST = 40;
/** What a picture between its lines would break up, or not show in. */
const BLOCKS = /^(?:Table|FencedCode|CodeBlock|HTMLBlock|CommentBlock|ProcessingInstructionBlock|SetextHeading\d|ListItem)$/;

/** The pictures in a text, with where they are. */
const picturesIn = (text) =>
  [...text.matchAll(/!\[\[([^\]|\n]+)(?:\|([^\]\n]*))?\]\]/g)]
    .filter((match) => isPicture(match[1].trim()))
    .map((match) => ({
      from: match.index,
      to: match.index + match[0].length,
      text: match[0],
      name: match[1].trim(),
      label: match[2] || "",
    }));

/** The pictures drawn in a table cell, which leaves out those in code. */
const picturesInCell = (text) => {
  const code = [...text.matchAll(/`[^`]+`/g)].map((match) => [match.index, match.index + match[0].length]);
  return picturesIn(text).filter((p) => !code.some(([from, to]) => p.from < to && p.to > from));
};

/** The picture an editor has selected, if that is all it has selected. */
export const selectedPicture = (state) => {
  const { from, to, empty } = state.selection.main;
  if (empty || to - from > 1000 || isCode(state, from)) return null;
  const text = state.sliceDoc(from, to);
  const [picture] = picturesIn(text);
  return picture?.text === text ? { ...picture, from, to } : null;
};

/** Where a moved picture was and is, so that redo ends up on it like the move did. */
const moved = StateEffect.define();

const isBlank = (text) => !/[^\s>]/.test(text);
const quoteOf = (text) => /^(?:[ \t]*>[ \t]?)*/.exec(text)[0];

/** What the page scrolls in, looking out through shadow roots. */
const scrollerOf = (element) => {
  for (let el = element; el; el = el.assignedSlot || el.parentNode || el.host) {
    if (!(el instanceof HTMLElement) || el.scrollHeight <= el.clientHeight) continue;
    if (/auto|scroll/.test(getComputedStyle(el).overflowY)) return el;
  }
  return document.scrollingElement;
};

/**
 * `getView()` is the note's editor and `getCell()` that of the table cell in use, or
 * null. A picture's place is either a range in the note, or `{table, row, column}`
 * and a range in that cell's text.
 */
export const createArrange = ({ getView, getCell }) => {
  // --------------------------------------------------------------- finding things

  const tableOf = (view) => (view === getView() ? null : view.dom.closest(".cm-np-table")?.npTable);

  /** The text of a cell, with what is being typed in it. */
  const cellText = ({ table, row, column }) => {
    const { active } = table;
    return active?.row === row && active.column === column
      ? active.view.state.doc.toString()
      : table.text(row, column);
  };

  const placeOf = (view, picture) => {
    const table = tableOf(view);
    return table ? { ...picture, table, row: table.active.row, column: table.active.column } : picture;
  };

  /** The picture an element on screen shows, in an editor or in a drawn cell. */
  const pictureAt = (element) => {
    const drawn = element.npPicture;
    if (drawn) {
      const from = drawn.view.posAtDOM(element);
      const picture = picturesIn(drawn.view.state.doc.toString()).find((p) => p.from === from);
      return picture && placeOf(drawn.view, picture);
    }
    const table = element.closest(".cm-np-table")?.npTable;
    const at = table?.cellAt(element);
    if (!at) return null;
    const cell = { table, row: at[0], column: at[1] };
    const picture = picturesInCell(cellText(cell))[Number(element.dataset.nth)];
    return picture && { ...picture, ...cell };
  };

  const current = () => {
    const view = getCell() || getView();
    const picture = selectedPicture(view.state);
    return picture && placeOf(view, picture);
  };

  /** Lines a picture can't go between: it would break what they make up, or not show. */
  const blocks = (state) => {
    const { doc } = state;
    const found = [];
    const tree = ensureSyntaxTree(state, doc.length, 200) || syntaxTree(state);
    const front = /^---\n[\s\S]*?\n---(?=\n|$)/.exec(doc.sliceString(0, 20000));
    if (front) found.push({ first: 1, last: doc.lineAt(front[0].length).number, fixed: true });
    tree.iterate({
      enter({ name, from, to }) {
        if (!BLOCKS.test(name)) return;
        found.push({ first: doc.lineAt(from).number, last: doc.lineAt(to).number, table: name === "Table" });
      },
    });
    return found;
  };

  /** The nearest place between lines to `above` that isn't inside a block. */
  const settle = (state, above) => {
    const all = blocks(state);
    // Outer blocks come before those in them.
    const block = all.find((b) => b.fixed && above < b.last) || all.find((b) => above >= b.first && above < b.last);
    if (!block) return above;
    return !block.fixed && above - block.first < block.last - above - 1 ? block.first - 1 : block.last;
  };

  // ---------------------------------------------------------------- changing text

  const select = (view, from, to, scroll = false) =>
    view.dispatch({ selection: { anchor: from, head: to }, scrollIntoView: scroll, annotations: tableEdit.of(true) });

  /** Give the selected picture a width, 0 for its own. */
  const resize = (picture, width) => {
    const view = picture.table?.active?.view || getView();
    const caption = picture.label.replace(/(?:^|\|)\d{1,4}(?:x\d+)?$/, "");
    const insert = `![[${[picture.name, caption, width].filter(Boolean).join("|")}]]`;
    if (insert === picture.text) return;
    view.dispatch({
      changes: { from: picture.from, to: picture.to, insert },
      selection: { anchor: picture.from, head: picture.from + insert.length },
      annotations: [tableEdit.of(true), isolateHistory.of("full")],
      userEvent: "input.resize",
    });
  };

  /** Whether a picture has its line to itself: "bare", or as all of a "list" item. */
  const isAlone = (doc, picture) => {
    const line = doc.lineAt(picture.from);
    const text = line.text.slice(quoteOf(line.text).length).trim();
    if (text === picture.text) return "bare";
    if (text.replace(/^(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?/, "") !== picture.text) return "";
    // With more in the item, its marker has to stay.
    const next = line.number < doc.lines ? doc.line(line.number + 1).text : "";
    return /^\s+\S/.test(next.slice(quoteOf(next).length)) ? "" : "list";
  };

  const withoutPicture = (text, { from, to }) => {
    const spaced = text[from - 1] === " " && (to === text.length || text[to] === " ");
    return text.slice(0, spaced ? from - 1 : from) + text.slice(to);
  };

  /** Take a picture out of the text, along with a line or gap that was only for it. */
  const removal = (doc, picture) => {
    const line = doc.lineAt(picture.from);
    if (!isAlone(doc, picture)) {
      return difference(line.from, line.text, withoutPicture(line.text, {
        from: picture.from - line.from,
        to: picture.to - line.from,
      }));
    }
    const blankAbove = line.number === 1 || isBlank(doc.line(line.number - 1).text);
    const next = line.number < doc.lines ? doc.line(line.number + 1) : null;
    const last = blankAbove && next && isBlank(next.text) ? next : line;
    if (last.number < doc.lines) return { from: line.from, to: last.to + 1, insert: "" };
    return { from: Math.max(0, line.from - 1), to: last.to, insert: "" };
  };

  /** Put a picture on a line of its own, below line `above`, or 0 for the top. */
  const insertion = (state, picture, above, apart) => {
    const { doc } = state;
    const all = blocks(state);
    const before = above > 0 ? doc.line(above).text : null;
    const after = above < doc.lines ? doc.line(above + 1).text : null;
    const quote = before !== null && after !== null && quoteOf(after).trim() ? quoteOf(before) : "";
    const inTable = (line) => all.some((b) => b.table && line >= b.first && line <= b.last);
    const gapBefore = before !== null && !isBlank(before) && (apart || inTable(above));
    // A line of dashes would make a heading of the picture above it.
    const gapAfter =
      after !== null && !isBlank(after) && (apart || inTable(above + 1) || /^[\s>]*(?:-+|=+)\s*$/.test(after));
    if (above === 0) {
      return { from: 0, insert: `${picture.text}${doc.length ? "\n" : ""}${gapAfter ? "\n" : ""}`, offset: 0 };
    }
    const gap = `\n${quote.trimEnd()}`;
    const lead = `${gapBefore ? gap : ""}\n${quote}`;
    return {
      from: doc.line(above).to,
      insert: `${lead}${picture.text}${gapAfter ? gap : ""}`,
      offset: lead.length,
    };
  };

  /** Move a picture to `{above}`, a line in the text, or `{table, row, column}`. */
  const move = (picture, target) => {
    const view = getView();
    const { state } = view;
    if (!target.table) target = { above: settle(state, target.above) };
    const { doc } = state;
    const changes = [];
    /** By table, then row: the cells that change. One row is always one change. */
    const rows = new Map();
    const setCell = (cell, text) => {
      if (!rows.has(cell.table)) rows.set(cell.table, new Map());
      const table = rows.get(cell.table);
      table.set(cell.row, { ...table.get(cell.row), [cell.column]: text });
    };
    const same = (a, b) => a.table === b.table && a.row === b.row && a.column === b.column;

    if (picture.table) {
      if (target.table && same(picture, target)) return false;
      setCell(picture, withoutPicture(cellText(picture), picture));
    } else {
      changes.push(removal(doc, picture));
    }

    let placed = null;
    if (target.table) {
      const text = cellText(target).trim();
      setCell(target, text ? `${text} ${picture.text}` : picture.text);
    } else {
      const alone = !picture.table && isAlone(doc, picture);
      const { number } = doc.lineAt(picture.table ? 0 : picture.from);
      let apart = true;
      if (alone) {
        let [first, last] = [number - 1, number];
        apart =
          alone === "list" ||
          (number === 1 || isBlank(doc.line(number - 1).text)) &&
          (number === doc.lines || isBlank(doc.line(number + 1).text));
        while (first > 0 && isBlank(doc.line(first).text)) first--;
        while (last < doc.lines && isBlank(doc.line(last + 1).text)) last++;
        // Where it already is.
        if (target.above >= first && target.above <= last) return false;
      }
      placed = insertion(state, picture, target.above, apart);
      changes.push({ from: placed.from, insert: placed.insert });
    }
    for (const [table, cells] of rows) {
      for (const [row, texts] of cells) changes.push(...table.cellChanges(row, texts));
    }

    const set = state.changes(changes);
    const at = placed && set.mapPos(placed.from, -1) + placed.offset;
    const tableFrom = target.table && set.mapPos(target.table.model.from, 1);
    const hadFocus = view.hasFocus || !!getCell();
    view.dispatch({
      changes: set,
      selection: placed ? { anchor: at, head: at + picture.text.length } : undefined,
      effects: moved.of({
        before: picture.table ? null : { from: picture.from, to: picture.to },
        after: placed && { from: at, to: at + picture.text.length },
      }),
      annotations: [tableEdit.of(true), isolateHistory.of("full")],
      scrollIntoView: !!placed,
      userEvent: "move.picture",
    });
    if (placed) {
      if (hadFocus) view.focus();
      return true;
    }
    const table = [...view.contentDOM.querySelectorAll(".cm-np-table")]
      .map((dom) => dom.npTable)
      .find((t) => t?.model.from === tableFrom);
    if (table) choose({ table, row: target.row, column: target.column }, -1);
    return true;
  };

  /** Select a picture in a table cell: the nth, or the last for -1. */
  const choose = ({ table, row, column }, nth) => {
    table.edit(row, column);
    const picture = picturesInCell(table.active.view.state.doc.toString()).at(nth);
    if (picture) select(table.active.view, picture.from, picture.to);
  };

  /** Move the selected picture past what is above or below it. */
  const step = (picture, down) => {
    const { state } = getView();
    const { doc } = state;
    const all = blocks(state);
    const lineOf = (pos) => doc.lineAt(pos).number;
    if (picture.table) {
      const { table, column } = picture;
      const row = picture.row + (down ? 1 : -1);
      if (row >= 0 && row < table.model.rows.length) return move(picture, { table, row, column });
      return move(picture, { above: down ? lineOf(table.model.to) : lineOf(table.model.from) - 1 });
    }
    const { number } = doc.lineAt(picture.from);
    if (!isAlone(doc, picture)) {
      const block = all.find((b) => number >= b.first && number <= b.last);
      return move(picture, { above: down ? (block?.last ?? number) : (block?.first ?? number) - 1 });
    }
    let line = number + (down ? 1 : -1);
    while (line >= 1 && line <= doc.lines && isBlank(doc.line(line).text)) line += down ? 1 : -1;
    if (line < 1 || line > doc.lines) return false;
    const block = all.find((b) => line >= b.first && line <= b.last);
    if (block?.fixed) return false;
    if (block) line = down ? block.last : block.first;
    return move(picture, { above: down ? line : line - 1 });
  };

  const remove = (picture) => {
    const annotations = [tableEdit.of(true), isolateHistory.of("full")];
    if (picture.table) {
      const { view } = picture.table.active;
      const text = view.state.doc.toString();
      const changes = difference(0, text, withoutPicture(text, picture));
      view.dispatch({ changes, selection: { anchor: changes.from }, annotations, userEvent: "delete" });
      return;
    }
    const view = getView();
    const { doc } = view.state;
    const changes = removal(doc, picture);
    // On the blank line above, rather than at the edge of a table that follows.
    const back = isAlone(doc, picture) && changes.from > 0 && changes.from === doc.lineAt(changes.from).from ? 1 : 0;
    view.dispatch({ changes, selection: { anchor: changes.from - back }, annotations, userEvent: "delete" });
  };

  /** What the buttons above the editor do to the selected picture. */
  const act = (action) => {
    const picture = current();
    if (!picture) return;
    if (action in WIDTHS) resize(picture, WIDTHS[action]);
    else if (action === "delete") remove(picture);
    else step(picture, action === "down");
  };

  // ------------------------------------------------------------------ the pointer

  /** What changed in the note since a press began: a picture arriving, say. */
  let since = null;

  /** Remember a picture through such changes. Returns where it is by then, if it is. */
  const keep = (picture) => {
    since = getView().state.changes().desc;
    return () => {
      const changed = !since.empty;
      if (!changed || !picture) return picture;
      if (picture.table) {
        const same = picture.table.dom.isConnected && picture.row < picture.table.model.rows.length;
        return same && cellText(picture).slice(picture.from, picture.to) === picture.text ? picture : null;
      }
      const [from, to] = [since.mapPos(picture.from, 1), since.mapPos(picture.to, -1)];
      return getView().state.sliceDoc(from, to) === picture.text ? { ...picture, from, to } : null;
    };
  };

  /** Follow a press until it ends. Escape, or losing the pointer, calls it off. */
  const track = (down, { onMove, onEnd }) => {
    const { pointerId } = down;
    const stop = (done, ev) => {
      window.removeEventListener("pointermove", moved, true);
      window.removeEventListener("pointerup", up, true);
      window.removeEventListener("pointercancel", cancel, true);
      window.removeEventListener("keydown", key, true);
      stopTracking = null;
      onEnd(done, ev);
    };
    const moved = (ev) => ev.pointerId === pointerId && onMove(ev);
    const up = (ev) => ev.pointerId === pointerId && stop(true, ev);
    const cancel = (ev) => ev.pointerId === pointerId && stop(false, ev);
    const key = (ev) => {
      if (ev.key !== "Escape") return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
      stop(false, ev);
    };
    window.addEventListener("pointermove", moved, true);
    window.addEventListener("pointerup", up, true);
    window.addEventListener("pointercancel", cancel, true);
    window.addEventListener("keydown", key, true);
    stopTracking = () => stop(false, down);
  };
  let stopTracking = null;

  /** Drag the corner of the selected picture. */
  const startResize = (ev, element) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    ev.stopPropagation();
    const img = element.querySelector("img");
    const picture = pictureAt(element);
    if (!img || !picture) return;
    const start = img.getBoundingClientRect().width;
    const room = picture.table ? picture.table.scroll.clientWidth : getView().contentDOM.clientWidth;
    const before = img.getAttribute("width");
    let width = 0;
    const kept = keep(picture);
    element.classList.add("cm-np-resizing");
    track(ev, {
      onMove: (now) => {
        width = Math.round(Math.min(room, Math.max(NARROWEST, start + now.clientX - ev.clientX)));
        img.width = width;
      },
      onEnd: (done) => {
        element.classList.remove("cm-np-resizing");
        const fresh = kept();
        if (done && width && fresh) {
          // As wide as there is room for: let it be, so it fits a phone and a desk.
          resize(fresh, width >= room && img.naturalWidth >= room ? 0 : width);
        } else if (before) img.setAttribute("width", before);
        else img.removeAttribute("width");
        getView().requestMeasure();
      },
    });
  };

  /** Where a picture let go of at this point would land, and how to show that. */
  const targetAt = ({ clientX: x, clientY: y }) => {
    const view = getView();
    const outer = view.dom.getBoundingClientRect();
    if (x < outer.left - 40 || x > outer.right + 40 || y < outer.top - 60 || y > outer.bottom + 60) return null;
    const inside = Math.min(Math.max(x, outer.left + 1), outer.right - 1);
    const table = view.root.elementFromPoint(inside, y)?.closest(".cm-np-table")?.npTable;
    const at = table?.view === view && table.cellAt(view.root.elementFromPoint(inside, y));
    if (at) return { table, row: at[0], column: at[1], cell: table.cells[at[0]][at[1]] };
    const { state } = view;
    const block = view.lineBlockAtHeight(y - view.documentTop);
    const below = y - view.documentTop > (block.top + block.bottom) / 2;
    const above = below ? state.doc.lineAt(block.to).number : state.doc.lineAt(block.from).number - 1;
    const settled = settle(state, above);
    let edge = below ? block.bottom : block.top;
    if (settled !== above) {
      edge = settled ? view.lineBlockAt(state.doc.line(settled).from).bottom : view.lineBlockAt(0).top;
    }
    return { above: settled, y: edge + view.documentTop };
  };

  /** Drag a picture to somewhere else. By touch that would be scrolling. */
  const startMove = (ev, element, onClick) => {
    if (ev.button !== 0) return;
    const view = getView();
    const touch = ev.pointerType === "touch";
    let mark = null;
    let target = null;
    let last = ev;
    let frame = 0;
    // Known from the start: a long way off, the picture itself is no longer drawn.
    const picture = pictureAt(element);
    const kept = keep(picture);
    const show = () => {
      target = targetAt(last);
      view.dom.querySelector(".cm-np-landing-cell")?.classList.remove("cm-np-landing-cell");
      target?.cell?.classList.add("cm-np-landing-cell");
      mark.hidden = !target || !!target.cell;
      if (!mark.hidden) mark.style.top = `${target.y - view.dom.getBoundingClientRect().top - 1}px`;
    };
    const scroll = () => {
      const scroller = scrollerOf(view.dom);
      const box = scroller === document.scrollingElement ? { top: 0, bottom: innerHeight } : scroller.getBoundingClientRect();
      const { clientY: y } = last;
      const by = y < box.top + 60 ? y - box.top - 60 : y > box.bottom - 60 ? y - box.bottom + 60 : 0;
      if (by) {
        scroller.scrollTop += by / 5;
        show();
      }
      frame = requestAnimationFrame(scroll);
    };
    track(ev, {
      onMove: (now) => {
        last = now;
        if (!mark) {
          if (touch || !picture || Math.hypot(now.clientX - ev.clientX, now.clientY - ev.clientY) < 6) return;
          mark = document.createElement("div");
          mark.className = "cm-np-landing";
          view.dom.append(mark);
          view.dom.classList.add("cm-np-moving");
          element.classList.add("cm-np-lifted");
          frame = requestAnimationFrame(scroll);
        }
        show();
      },
      onEnd: (done, end) => {
        if (!mark) {
          if (done && Math.hypot(end.clientX - ev.clientX, end.clientY - ev.clientY) < 10) onClick?.();
          return;
        }
        cancelAnimationFrame(frame);
        if (done) show();
        mark.remove();
        view.dom.classList.remove("cm-np-moving");
        view.dom.querySelector(".cm-np-landing-cell")?.classList.remove("cm-np-landing-cell");
        element.classList.remove("cm-np-lifted");
        const fresh = done && target && kept();
        if (fresh) move(fresh, target);
      },
    });
  };

  /** A press on a picture an editor shows: a click selects it, a drag moves it. */
  const press = (ev, element) => {
    const { view } = element.npPicture;
    startMove(ev, element, () => {
      // Or the buttons would go on being about the cell.
      const cell = getCell();
      if (cell && cell !== view) tableOf(cell)?.close();
      const picture = element.isConnected && pictureAt(element);
      if (!picture) return;
      // By touch focus would bring up a keyboard over half the note.
      if (ev.pointerType !== "touch") view.focus();
      select(view, picture.from, picture.to);
    });
  };

  /** A press on a picture in a cell that isn't being edited. */
  const pressInCell = (ev, img) =>
    startMove(ev, img, () => {
      const picture = pictureAt(img);
      if (!picture) return;
      choose(picture, Number(img.dataset.nth));
    });

  const withSelected = (run) => (view) => {
    const picture = selectedPicture(view.state);
    if (!picture) return false;
    run(placeOf(view, picture), view);
    return true;
  };

  return {
    act,
    press,
    pressInCell,
    startResize,
    /** Keys for a selected picture, for the note and its cells. */
    extension: [
      EditorView.updateListener.of((update) => {
        if (update.view !== getView()) return;
        if (update.docChanged) since = since?.composeDesc(update.changes);
        for (const tr of update.transactions) {
          if (!tr.isUserEvent("undo") && !tr.isUserEvent("redo")) continue;
          const place = tr.effects.find((effect) => effect.is(moved))?.value.after;
          if (!place) continue;
          queueMicrotask(() => {
            if (update.view.state !== update.state || place.to > update.state.doc.length) return;
            if (picturesIn(update.state.sliceDoc(place.from, place.to)).length) select(update.view, place.from, place.to);
          });
        }
      }),
      invertedEffects.of((tr) =>
        tr.effects
          .filter((effect) => effect.is(moved))
          .map(({ value }) => moved.of({ before: value.after, after: value.before })),
      ),
      Prec.highest(
        keymap.of([
          { key: "Alt-ArrowUp", run: withSelected((picture) => step(picture, false)) },
          { key: "Alt-ArrowDown", run: withSelected((picture) => step(picture, true)) },
          { key: "Backspace", run: withSelected(remove) },
          { key: "Delete", run: withSelected(remove) },
          // On past it: as for any selection, Enter would replace the picture.
          { key: "Enter", run: withSelected((picture, view) => view.dispatch({ selection: { anchor: picture.to } })) },
          { key: "Escape", run: withSelected((picture, view) => view.dispatch({ selection: { anchor: picture.to } })) },
        ]),
      ),
    ],
    destroy: () => stopTracking?.(),
  };
};

export const arrangeTheme = EditorView.baseTheme({
  ".cm-np-picture": { position: "relative", cursor: "grab", touchAction: "manipulation" },
  ".cm-np-table img[data-picture]": { cursor: "grab" },
  ".cm-np-picture.cm-np-selected img": { outline: "2px solid var(--primary-color)", outlineOffset: "-2px" },
  ".cm-np-handle": {
    display: "none",
    position: "absolute",
    // Within the picture: past the edge of the note it would make that scroll.
    right: "4px",
    bottom: "4px",
    width: "16px",
    height: "16px",
    boxSizing: "border-box",
    borderRadius: "50%",
    border: "2px solid var(--card-background-color, white)",
    background: "var(--primary-color)",
    cursor: "nwse-resize",
    touchAction: "none",
    zIndex: "1",
  },
  // Easier to hit than it looks.
  ".cm-np-handle::after": { content: '""', position: "absolute", inset: "-20px -4px -4px -20px" },
  ".cm-np-selected .cm-np-handle": { display: "block" },
  ".cm-np-lifted": { opacity: "0.4" },
  "&.cm-np-moving, &.cm-np-moving *": { cursor: "grabbing !important" },
  ".cm-np-landing": {
    position: "absolute",
    left: "0",
    right: "0",
    height: "3px",
    borderRadius: "2px",
    background: "var(--primary-color)",
    pointerEvents: "none",
    zIndex: "2",
  },
  ".cm-np-landing-cell": { boxShadow: "inset 0 0 0 2px var(--primary-color)" },
});
