/*
 * Tables in the formatted view. A table is always drawn as one: its Markdown never
 * shows. Clicking a cell puts a small editor in that cell alone, with the same live
 * preview, shortcuts and note suggestions as the rest of the note. Each change is
 * written straight to that cell in the document, so undo, saving and the Markdown
 * mode need to know nothing about it.
 */

import { filesIn } from "./images.js";
import { isolateHistory, redo, undo } from "@codemirror/commands";
import { syntaxTree } from "@codemirror/language";
import { Annotation, EditorState, Prec, StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType, keymap } from "@codemirror/view";

/** Marks changes made by the table itself, which know where the cells are. */
export const tableEdit = Annotation.define();
/** Marks the document's text being put into a cell's editor. */
const fromDocument = Annotation.define();
/** Rebuild the tables: links or pictures in them resolve differently. */
export const redrawTables = StateEffect.define();

// ------------------------------------------------------------- reading a table

/** What a row is indented or quoted with. */
const PREFIX = /^(?:[ \t]*>)*[ \t]*/;

/** A cell's text as it's edited: no escapes, and line breaks as line breaks. */
const fromSource = (source) =>
  source.trim().replace(/\\\|/g, "|").replace(/<br\s*\/?>/gi, "\n");

/** Where in a cell's source a position in its text is. */
const sourceOffset = (source, offset) => {
  let at = source.length - source.trimStart().length;
  const end = source.trimEnd().length;
  for (; offset > 0 && at < end; offset--) at += /^(?:\\\||<br\s*\/?>)/i.exec(source.slice(at))?.[0].length ?? 1;
  return at;
};

const toSource = (text) =>
  text
    .trim()
    .replace(/(\\*)\|/g, (match, slashes) => (slashes.length % 2 ? match : `${slashes}\\|`))
    .replace(/[ \t]*\n[ \t]*/g, "<br>");

const parseRow = (line, start) => {
  const prefix = PREFIX.exec(line)[0];
  const end = line.trimEnd().length;
  const opened = line[prefix.length] === "|";
  const cells = [];
  let from = prefix.length + (opened ? 1 : 0);
  let closed = false;
  for (let i = from; i < end; i++) {
    if (line[i] === "\\") {
      i += 1;
    } else if (line[i] === "|") {
      cells.push({ from: start + from, to: start + i, source: line.slice(from, i) });
      from = i + 1;
      closed = from >= end;
    }
  }
  if (!closed && from < end) cells.push({ from: start + from, to: start + end, source: line.slice(from, end) });
  for (const cell of cells) cell.text = fromSource(cell.source);
  return { from: start, to: start + line.length, prefix, whole: opened && closed, cells };
};

const parseTable = (source, from) => {
  const lines = [];
  for (const line of source.split("\n")) {
    lines.push(parseRow(line, from));
    from += line.length + 1;
  }
  const [head, delimiter, ...body] = lines;
  return {
    from: head.from,
    to: lines[lines.length - 1].to,
    lines,
    rows: [head, ...body],
    columns: head.cells.length,
    align: head.cells.map((_cell, i) => {
      const mark = delimiter?.cells[i]?.text || "";
      return /^:-+:$/.test(mark) ? "center" : /-:$/.test(mark) ? "right" : /^:/.test(mark) ? "left" : "";
    }),
  };
};

const rowSource = (prefix, sources) => `${prefix}| ${sources.join(" | ")} |`;

/** The smallest change that turns `before`, which starts at `from`, into `after`. */
export const difference = (from, before, after) => {
  let start = 0;
  while (start < before.length && start < after.length && before[start] === after[start]) start++;
  let end = 0;
  const most = Math.min(before.length, after.length) - start;
  while (end < most && before[before.length - 1 - end] === after[after.length - 1 - end]) end++;
  return { from: from + start, to: from + before.length - end, insert: after.slice(start, after.length - end) };
};

// ------------------------------------------------------------- one drawn table

const ACTIONS = [
  ["addRow", "Add row", "table-row-plus-after"],
  ["addColumn", "Add column", "table-column-plus-after"],
  ["deleteRow", "Delete row", "table-row-remove"],
  ["deleteColumn", "Delete column", "table-column-remove"],
  ["deleteTable", "Delete table", "table-remove"],
];

class DrawnTable {
  constructor(view, options, widget) {
    this.view = view;
    this.options = options;
    this.active = null;
    this.dom = document.createElement("div");
    this.dom.className = "cm-np-table";
    this.dom.npTable = this;
    // Focusable, so selecting text in the table takes focus from the editor,
    // which would otherwise put its own cursor back over the selection.
    this.dom.tabIndex = -1;
    this.scroll = document.createElement("div");
    this.scroll.className = "cm-np-table-scroll";
    this.bar = document.createElement("div");
    this.bar.className = "cm-np-table-bar";
    this.bar.setAttribute("role", "toolbar");
    this.bar.setAttribute("aria-label", "Table");
    this.bar.hidden = true;
    this.bar.addEventListener("mousedown", (ev) => ev.preventDefault());
    for (const [action, label, icon] of ACTIONS) {
      const button = document.createElement("button");
      button.type = "button";
      button.title = label;
      button.dataset.table = action;
      button.setAttribute("aria-label", label);
      button.innerHTML = `<ha-icon icon="mdi:${icon}"></ha-icon>`;
      button.addEventListener("click", () => this.active && this[action](this.active.row, this.active.column));
      this.bar.append(button);
    }
    this.status = document.createElement("div");
    this.status.className = "cm-np-table-status";
    this.status.setAttribute("role", "status");
    this.dom.append(this.scroll, this.status, this.bar);
    this.dom.addEventListener("pointerdown", (ev) => {
      this.press = [ev.clientX, ev.clientY];
      if (ev.target.matches("img[data-picture]")) this.options.pressPicture(ev, ev.target);
    });
    // Or the press would start selecting text, and the drag with it.
    this.dom.addEventListener("mousedown", (ev) => ev.target.matches("img[data-picture]") && ev.preventDefault());
    this.dom.addEventListener("click", (ev) => this.click(ev));
    this.dom.addEventListener("focusout", () => setTimeout(() => this.checkFocus()));
    this.dom.addEventListener("dragover", (ev) => {
      if (ev.dataTransfer?.types.includes("Files")) ev.preventDefault();
    });
    this.dom.addEventListener("drop", (ev) => this.drop(ev));
    this.draw(widget);
  }

  /** Build the whole table. */
  draw(widget) {
    this.widget = widget;
    this.model = widget.model;
    const table = document.createElement("table");
    const head = table.createTHead();
    const body = table.createTBody();
    this.cells = widget.html.map((row, r) => {
      const tr = (r ? body : head).insertRow();
      return row.map((html, c) => {
        const cell = document.createElement(r ? "td" : "th");
        if (this.model.align[c]) cell.style.textAlign = this.model.align[c];
        this.show(cell, html);
        tr.append(cell);
        return cell;
      });
    });
    this.scroll.replaceChildren(table);
  }

  show(cell, html) {
    cell.innerHTML = html;
    this.options.hydrate(cell, () => this.view.requestMeasure());
  }

  /** Take a changed document into the same elements, so the cell in use stays put. */
  update(widget) {
    const before = this.widget;
    const same =
      before.html.length === widget.html.length &&
      before.model.columns === widget.model.columns &&
      before.model.align.join() === widget.model.align.join();
    if (!same) {
      const { active } = this;
      this.close();
      this.draw(widget);
      // Undo took the row away, say: carry on in the cell nearest to it.
      if (active) {
        queueMicrotask(() => {
          if (!this.active && this.dom.isConnected && this.options.lostFocus()) this.edit(active.row, active.column);
        });
      }
      return;
    }
    this.widget = widget;
    this.model = widget.model;
    widget.html.forEach((row, r) =>
      row.forEach((html, c) => {
        if (this.active?.row === r && this.active.column === c) this.sync();
        else if (html !== before.html[r][c]) this.show(this.cells[r][c], html);
      }),
    );
  }

  destroy() {
    this.close();
  }

  // ---------------------------------------------------------- editing one cell

  text(row, column) {
    return this.model.rows[row]?.cells[column]?.text ?? "";
  }

  /** Where in the document a position in the cell's text is. */
  position(row, column, offset) {
    const cell = this.model.rows[row]?.cells[column];
    if (!cell) return this.model.rows[row]?.to ?? this.model.to;
    if (!cell.source.trim()) return Math.min(cell.from + 1, cell.to);
    return cell.from + sourceOffset(cell.source, offset);
  }

  /** Put the editor in a cell. `at` is "start", "end", "all" or a point on screen. */
  edit(row, column, at = "end") {
    row = Math.max(0, Math.min(row, this.model.rows.length - 1));
    column = Math.max(0, Math.min(column, this.model.columns - 1));
    if (this.active?.row !== row || this.active.column !== column) {
      this.close();
      const parent = this.cells[row][column];
      parent.replaceChildren();
      parent.classList.add("cm-np-editing");
      const view = new EditorView({
        parent,
        root: this.view.root,
        state: EditorState.create({
          doc: this.text(row, column),
          extensions: [
            Prec.high(keymap.of(this.keys())),
            this.options.cellExtensions((files, offset) => this.addFiles(files, offset)),
            EditorView.contentAttributes.of({ "aria-label": `Row ${row + 1}, column ${column + 1}` }),
            EditorView.updateListener.of((update) => {
              if (update.docChanged && !update.transactions.some((tr) => tr.annotation(fromDocument))) {
                this.write(update.transactions.some((tr) => tr.annotation(isolateHistory)));
              }
              if (update.docChanged || update.selectionSet) this.options.onCell(update.view);
            }),
          ],
        }),
      });
      this.active = { row, column, view };
      this.bar.hidden = false;
      this.bar.querySelector('[data-table="deleteRow"]').disabled = row === 0;
      // The note's own cursor goes along, for when the mode is switched.
      this.view.dispatch({ selection: { anchor: this.position(row, column, 0) }, annotations: tableEdit.of(true) });
    }
    const { view } = this.active;
    const { length } = view.state.doc;
    let selection = { anchor: at === "start" ? 0 : length };
    if (at === "all") selection = { anchor: 0, head: length };
    else if (at.x !== undefined) selection = { anchor: view.posAtCoords(at, false) };
    view.focus();
    view.dispatch({ selection, scrollIntoView: true });
    this.options.onCell(view);
    this.view.requestMeasure();
  }

  /** Back to a drawn cell. */
  close() {
    if (!this.active) return;
    const { row, column, view } = this.active;
    this.active = null;
    view.destroy();
    const cell = this.cells[row][column];
    cell.classList.remove("cm-np-editing");
    this.show(cell, this.widget.html[row]?.[column] ?? "");
    this.bar.hidden = true;
    this.options.onCell(null);
  }

  checkFocus() {
    const focused = this.view.root.activeElement;
    // The bar above the editor works on this cell, so it stays open for that.
    if (!this.active || this.dom.contains(focused) || focused?.closest?.(".cm-np-bar")) return;
    this.close();
    this.view.requestMeasure();
  }

  /** The cell's text changed: change just that cell in the document. */
  write(apart) {
    const { row, column, view } = this.active;
    const changes = this.cellChanges(row, { [column]: view.state.doc.toString() });
    if (!changes.length) return;
    // What is one step to undo in the cell is one step in the document.
    const annotations = apart ? [tableEdit.of(true), isolateHistory.of("full")] : tableEdit.of(true);
    this.view.dispatch({ changes, annotations, userEvent: "input.type" });
  }

  /** The changes that give cells of a row new texts, by column. */
  cellChanges(row, texts) {
    const line = this.model.rows[row];
    const changed = Object.entries(texts)
      .map(([column, text]) => [line.cells[column], toSource(text), column])
      .filter(([cell, source]) => !cell || source !== cell.source.trim());
    if (!changed.length) return [];
    if (line.whole && changed.every(([cell]) => cell)) {
      return changed.map(([cell, source]) => difference(cell.from, cell.source, source ? ` ${source} ` : "  "));
    }
    // A row short of cells or of its outer pipes: write it out in full.
    const sources = this.sources(line);
    for (const [, source, column] of changed) sources[column] = source;
    return [difference(line.from, this.view.state.sliceDoc(line.from, line.to), rowSource(line.prefix, sources))];
  }

  /** The document changed under the cell in use, by undo or from elsewhere. */
  sync() {
    const { row, column, view } = this.active;
    const now = view.state.doc.toString();
    const text = this.text(row, column);
    if (fromSource(toSource(now)) === text) return;
    const changes = difference(0, now, text);
    // After what undo brought back or a picture added, as it is anywhere else.
    view.dispatch({
      changes,
      selection: { anchor: changes.from + changes.insert.length },
      annotations: fromDocument.of(true),
    });
  }

  /** A row's cells, with any it has beyond the header's. They aren't drawn, but stay. */
  sources(line) {
    const extra = line.cells.slice(this.model.columns).map((cell) => cell.source.trim());
    return [...this.model.align.map((_align, i) => line.cells[i]?.source.trim() ?? ""), ...extra];
  }

  keys() {
    const edge = (forward) => (view) => {
      const range = view.state.selection.main;
      if (!range.empty) return false;
      const next = view.moveVertically(range, forward);
      const here = view.coordsAtPos(range.head);
      const there = view.coordsAtPos(next.head);
      // Still a line to go within the cell.
      if (here && there && Math.abs(here.top - there.top) > 2) return false;
      return this.move(forward ? 1 : -1);
    };
    const side = (forward) => (view) => {
      const range = view.state.selection.main;
      if (!range.empty || range.head !== (forward ? view.state.doc.length : 0)) return false;
      return this.step(forward);
    };
    return [
      { key: "Tab", run: () => this.step(true, true), shift: () => this.step(false, true) },
      {
        key: "Enter",
        run: () => {
          const { row, column } = this.active;
          if (row < this.model.rows.length - 1) this.edit(row + 1, column);
          else this.addRow(row, column);
          return true;
        },
        shift: (view) => {
          view.dispatch(view.state.replaceSelection("\n"), { userEvent: "input" });
          return true;
        },
      },
      { key: "ArrowUp", run: edge(false) },
      { key: "ArrowDown", run: edge(true) },
      { key: "ArrowLeft", run: side(false) },
      { key: "ArrowRight", run: side(true) },
      { key: "Escape", run: () => this.leave(true) },
      { key: "Mod-z", run: () => undo(this.view) || true, preventDefault: true },
      { key: "Mod-y", run: () => redo(this.view) || true, preventDefault: true },
      { key: "Mod-Shift-z", run: () => redo(this.view) || true, preventDefault: true },
    ];
  }

  /** To the cell above or below, or out of the table. */
  move(rows) {
    const row = this.active.row + rows;
    if (row < 0 || row >= this.model.rows.length) return this.leave(rows > 0);
    this.edit(row, this.active.column);
    return true;
  }

  /** To the next or previous cell, in reading order. Tab past the end adds a row. */
  step(forward, byTab = false) {
    let { row, column } = this.active;
    column += forward ? 1 : -1;
    if (column < 0 || column >= this.model.columns) {
      row += forward ? 1 : -1;
      column = forward ? 0 : this.model.columns - 1;
    }
    if (row >= this.model.rows.length && byTab) this.addRow(row - 1, 0);
    else if (row < 0 || row >= this.model.rows.length) this.leave(forward);
    else this.edit(row, column, byTab ? "all" : forward ? "start" : "end");
    return true;
  }

  /** On to the text below or above the table, making a line for it if there's none. */
  leave(below) {
    const { from, to } = this.model;
    const { doc } = this.view.state;
    const spec = { annotations: tableEdit.of(true), scrollIntoView: true };
    if (below) {
      if (to === doc.length) spec.changes = { from: to, insert: "\n\n" };
      spec.selection = { anchor: to + (spec.changes ? 2 : 1) };
    } else {
      if (from === 0) spec.changes = { from: 0, insert: "\n\n" };
      spec.selection = { anchor: spec.changes ? 0 : from - 1 };
    }
    this.close();
    this.view.focus();
    this.view.dispatch(spec);
    return true;
  }

  // -------------------------------------------------------------- the whole table

  change(changes, userEvent) {
    this.view.dispatch({ changes, annotations: tableEdit.of(true), userEvent });
  }

  addRow(row, column) {
    // Below the header comes the line of dashes, and a row goes after that.
    const line = row === 0 ? this.model.lines[1] : this.model.rows[row];
    const insert = `\n${rowSource(this.model.lines[0].prefix, this.model.align.map(() => ""))}`;
    this.change({ from: line.to, insert }, "input");
    this.edit(row + 1, column);
  }

  deleteRow(row, column) {
    if (row === 0) return;
    const line = this.model.rows[row];
    this.change({ from: line.from - 1, to: line.to }, "delete");
    this.edit(row, column);
  }

  columns(alter) {
    return this.model.lines.map((line, i) => {
      const sources = this.sources(line);
      if (i === 1) sources.forEach((mark, c) => (sources[c] = mark || "---"));
      alter(sources, i === 1 ? "---" : "");
      return difference(line.from, this.view.state.sliceDoc(line.from, line.to), rowSource(line.prefix, sources));
    });
  }

  addColumn(row, column) {
    this.change(this.columns((sources, blank) => sources.splice(column + 1, 0, blank)), "input");
    this.edit(row, column + 1);
  }

  deleteColumn(row, column) {
    if (this.model.columns === 1) {
      this.deleteTable();
      return;
    }
    this.change(this.columns((sources) => sources.splice(column, 1)), "delete");
    this.edit(row, column);
  }

  deleteTable() {
    const { from, to } = this.model;
    const { view } = this;
    this.close();
    view.focus();
    view.dispatch({
      changes: { from, to },
      selection: { anchor: from },
      annotations: tableEdit.of(true),
      userEvent: "delete",
    });
  }

  // ------------------------------------------------------------------- the mouse

  cellAt(target) {
    const cell = target.closest?.("td, th");
    const row = this.cells.findIndex((cells) => cells.includes(cell));
    return row < 0 ? null : [row, this.cells[row].indexOf(cell)];
  }

  click(ev) {
    if (ev.target.closest("a, button, img[data-picture], .cm-editor .cm-np-editing")) return;
    const at = this.cellAt(ev.target);
    if (!at || (this.active?.row === at[0] && this.active.column === at[1])) return;
    // The end of dragging over text to copy it, not a click.
    const [x, y] = this.press || [ev.clientX, ev.clientY];
    if (ev.shiftKey || Math.hypot(ev.clientX - x, ev.clientY - y) > 5) return;
    this.edit(...at, { x: ev.clientX, y: ev.clientY });
  }

  drop(ev) {
    if (!ev.dataTransfer?.files.length || ev.defaultPrevented) return;
    ev.preventDefault();
    const files = filesIn(ev.dataTransfer);
    const at = this.cellAt(ev.target);
    if (!at) {
      this.options.addFiles(files, this.model.to);
      return;
    }
    this.edit(...at);
    this.addFiles(files, this.active.view.state.doc.length);
  }

  /** Where the cursor is in the document, with its cell's spaces at the start left out. */
  cursor(offset = this.active.view.state.selection.main.head) {
    const { row, column, view } = this.active;
    const text = view.state.doc.toString();
    return this.position(row, column, Math.max(0, offset - (text.length - text.trimStart().length)));
  }

  addFiles(files, offset) {
    this.addAt(files, this.cursor(offset));
  }

  /** The editor's own sign of a picture on its way would be behind the table. */
  async addAt(files, pos, asFiles = false) {
    const upload = this.options.addFiles(files, pos, true, asFiles);
    if (!upload) return;
    const status = upload.draw();
    this.status.append(status);
    await upload.finished;
    status.remove();
  }
}

class TableWidget extends WidgetType {
  constructor(source, from, options) {
    super();
    this.options = options;
    this.source = source;
    this.model = parseTable(source, from);
    this.html = this.model.rows.map((row) =>
      this.model.align.map((_align, i) => options.renderInline(row.cells[i]?.text ?? "")),
    );
    this.key = JSON.stringify([from, source, this.html]);
  }

  // The rendered HTML as well as the source: the same source renders differently
  // once its links resolve.
  eq(other) {
    return other.key === this.key;
  }

  toDOM(view) {
    return new DrawnTable(view, this.options, this).dom;
  }

  updateDOM(dom) {
    if (!dom.npTable) return false;
    dom.npTable.update(this);
    return true;
  }

  destroy(dom) {
    dom.npTable?.destroy();
  }

  // Everything in a table is the table's to handle, or the browser's.
  ignoreEvent() {
    return true;
  }
}

// ------------------------------------------------------- tables among the text

/**
 * The extension that draws every table. `options` has:
 * `renderInline(text)`, the HTML of a cell; `hydrate(element, onResize)`, which
 * loads the pictures in it; `pressPicture(event, img)`, for a press on one of them;
 * `cellExtensions(addFiles)`, what a cell's editor is
 * made of; `addFiles(files, position, inTable, asFiles)`; and `onCell(view)`, called with
 * the editor of the cell in use, or null.
 */
export const tables = (options) => {
  const build = (state) => {
    const found = [];
    const decorations = [];
    syntaxTree(state).iterate({
      enter(node) {
        if (node.name !== "Table") return undefined;
        const first = state.doc.lineAt(node.from);
        const { to } = state.doc.lineAt(node.to);
        // A table that starts on the line of a list's bullet stays as it is.
        if (!/^[\s>]*$/.test(state.sliceDoc(first.from, node.from))) return false;
        found.push({ from: first.from, to });
        decorations.push(
          Decoration.replace({
            widget: new TableWidget(state.sliceDoc(first.from, to), first.from, options),
            block: true,
          }).range(first.from, to),
        );
        return false;
      },
    });
    return { found, decorations: Decoration.set(decorations) };
  };

  const field = StateField.define({
    create: build,
    update(value, tr) {
      return tr.docChanged ||
        tr.effects.some((effect) => effect.is(redrawTables)) ||
        syntaxTree(tr.startState) !== syntaxTree(tr.state)
        ? build(tr.state)
        : value;
    },
    provide: (f) => [
      EditorView.decorations.from(f, (value) => value.decorations),
      // A selection takes in all of a table or none of it.
      EditorView.atomicRanges.of((view) => view.state.field(f).decorations),
    ],
  });

  const drawnAt = (view, from) =>
    [...view.contentDOM.querySelectorAll(".cm-np-table")]
      .map((dom) => dom.npTable)
      .find((table) => table?.view === view && table.model.from === from);

  /** Move into a table: to the cell a position is in, or its first or last cell. */
  const enter = (view, table, at) => {
    const drawn = drawnAt(view, table.from);
    if (!drawn) return false;
    const { rows, columns } = drawn.model;
    if (at === "first") drawn.edit(0, 0, "start");
    else if (at === "last") drawn.edit(rows.length - 1, columns - 1);
    else if (at === "below") drawn.edit(rows.length - 1, 0);
    else {
      const row = Math.max(0, rows.findLastIndex((line) => line.from <= at.from));
      const column = Math.max(0, rows[row].cells.findLastIndex((cell) => cell.from <= at.from));
      drawn.edit(row, column, at.empty ? "end" : "all");
    }
    return true;
  };

  /** Keys that would step over a table, or join a line onto it, go into it instead. */
  const into = (forward, move, at) => (view) => {
    const range = view.state.selection.main;
    if (!range.empty) return false;
    const next = move(view, range);
    const found = view.state.field(field).found;
    const table = forward
      ? found.find((t) => t.from > range.head && next >= t.from)
      : found.findLast((t) => t.to < range.head && next <= t.to);
    return !!table && enter(view, table, at);
  };
  const byLine = (forward) => (view, range) => view.moveVertically(range, forward).head;
  const byChar = (forward) => (_view, range) => range.head + (forward ? 1 : -1);

  /**
   * A table needs a blank line on either side: text right below it is another row,
   * and text right above it stops it being a table. Whatever typing, pasting or
   * deleting would leave there is moved off by as many lines as it takes.
   */
  const guard = EditorState.transactionFilter.of((tr) => {
    if (!tr.docChanged || tr.annotation(tableEdit)) return tr;
    if (tr.isUserEvent("move")) {
      // Moving lines past a table, or up against one, would mix the two.
      let near = false;
      tr.changes.iterChangedRanges((from, to) => {
        near ||= tr.startState.field(field).found.some((t) => from <= t.to + 1 && to >= t.from - 1);
      });
      return near ? [] : tr;
    }
    if (!tr.isUserEvent("input") && !tr.isUserEvent("delete")) return tr;
    const changes = [];
    tr.changes.iterChanges((from, to, _fromB, _toB, inserted) => changes.push({ from, to, insert: inserted.toString() }));
    if (changes.length !== 1) return tr;
    const [{ from, to, insert }] = changes;
    const { doc } = tr.startState;
    const { found } = tr.startState.field(field);
    const isBlank = (text) => !/[^\s>]/.test(text);
    const missing = (gap) => Math.max(0, 2 - gap.split("\n").length + 1);
    // Added lines are quoted or indented like the ones they're added to.
    const prefixAt = (pos) => PREFIX.exec(doc.lineAt(pos).text)[0];
    let before = "";
    let after = "";
    const above = found.findLast((t) => t.to <= from);
    if (above && isBlank(doc.sliceString(above.to, from))) {
      const text = doc.sliceString(above.to, from) + insert + doc.sliceString(to, Math.min(to + 200, doc.length));
      if (!isBlank(text)) before = `\n${prefixAt(from)}`.repeat(missing(/^[\s>]*/.exec(text)[0]));
    }
    const below = found.find((t) => t.from >= to);
    if (below && isBlank(doc.sliceString(to, below.from))) {
      const text = doc.sliceString(Math.max(0, from - 200), from) + insert + doc.sliceString(to, below.from);
      const lines = isBlank(text) ? 0 : missing(/[\s>]*$/.exec(text)[0]);
      const prefix = prefixAt(to);
      if (to < below.from) after = `\n${prefix}`.repeat(lines);
      else if (lines) after = `${lines === 2 ? "\n" : ""}${prefix}\n`;
    }
    if (!before && !after) return tr;
    return {
      changes: { from, to, insert: before + insert + after },
      selection: { anchor: from + (insert ? before.length + insert.length : 0) },
      effects: tr.effects,
      userEvent: tr.isUserEvent("delete") ? "delete" : "input",
      scrollIntoView: true,
    };
  });

  /** A cursor that lands in a table goes to the cell it landed in. */
  const follow = EditorView.updateListener.of((update) => {
    const { view, state } = update;
    if (!view.hasFocus || !(update.selectionSet || update.docChanged || update.focusChanged || !update.startState.field(field, false))) return;
    if (update.transactions.some((tr) => tr.annotation(tableEdit))) return;
    const range = state.selection.main;
    const table = state.field(field).found.find((t) => range.from >= t.from && range.to <= t.to);
    if (!table) return;
    const pointer = update.transactions.some((tr) => tr.isUserEvent("select.pointer"));
    queueMicrotask(() => {
      if (view.state !== state || !view.hasFocus) return;
      const drawn = drawnAt(view, table.from);
      // A click in the empty space around a table is for writing there.
      if (drawn && pointer && range.empty && (range.head === table.to || range.head === table.from)) {
        drawn.leave(range.head === table.to);
      } else {
        enter(view, table, range);
      }
    });
  });

  return [
    field,
    guard,
    follow,
    keymap.of([
      { key: "ArrowDown", run: into(true, byLine(true), "first") },
      { key: "ArrowUp", run: into(false, byLine(false), "below") },
      { key: "ArrowRight", run: into(true, byChar(true), "first") },
      { key: "ArrowLeft", run: into(false, byChar(false), "last") },
      { key: "Delete", run: into(true, byChar(true), "first") },
      { key: "Backspace", run: into(false, byChar(false), "last") },
    ]),
  ];
};
