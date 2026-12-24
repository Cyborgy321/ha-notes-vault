/*
 * Callouts and diagrams in the formatted view.
 *
 * A callout is a quote that starts with `[!type]`, the way Obsidian writes them. Its
 * lines stay text, coloured, with an icon in place of the `[!type]` that picks another
 * type. A diagram is a ```mermaid code block. It's drawn in place of its source, and
 * below it while the cursor is in there.
 */

import { syntaxTree } from "@codemirror/language";
import { StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType, keymap } from "@codemirror/view";

/** `[!type]`, whether it folds, and the space before its title. */
const CALLOUT = /^>[ \t]?(\[!([^\]\n]+)\][+-]?[ \t]*)(.*)$/;

/** The callout a quote is, or null: its type, where that's written, and its title. */
export const calloutAt = (state, quote) => {
  const line = state.doc.lineAt(quote.from);
  const match = CALLOUT.exec(state.sliceDoc(quote.from, line.to));
  if (!match) return null;
  const from = quote.from + match[0].indexOf("[!");
  return { type: match[2], from, to: from + match[1].length, title: match[3].trim(), line };
};

class CalloutWidget extends WidgetType {
  /** `looks` is `{types: [[type, name]], of(type)}`, the latter as `{name, colour, icon}`. */
  constructor(type, titled, looks) {
    super();
    this.type = type;
    this.titled = titled;
    this.looks = looks;
  }

  eq(other) {
    return other.type === this.type && other.titled === this.titled;
  }

  toDOM(view) {
    const look = this.looks.of(this.type);
    const el = document.createElement("span");
    el.className = "cm-np-callout-type";
    const icon = document.createElement("span");
    icon.className = "cm-np-callout-icon";
    icon.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${look.icon}"></path></svg>`;
    // The device's own list, over the icon and unseen, which works on a phone too.
    const select = document.createElement("select");
    select.setAttribute("aria-label", "Kind of callout");
    select.title = "Change the kind of callout";
    for (const [type, name] of this.looks.types) select.add(new Option(name, type, false, type === look.type));
    select.addEventListener("change", () => {
      const at = view.posAtDOM(el);
      const old = /^\[!([^\]\n]+)\]/.exec(view.state.doc.lineAt(at).text.slice(at - view.state.doc.lineAt(at).from));
      if (!old) return;
      view.dispatch({ changes: { from: at + 2, to: at + 2 + old[1].length, insert: select.value }, userEvent: "input.format" });
    });
    icon.append(select);
    el.append(icon);
    if (!this.titled) el.append(look.name);
    return el;
  }

  // The list is its own; a click on the name goes to the text.
  ignoreEvent(ev) {
    return ev.target.localName === "select";
  }
}

/** Decorate the lines of a quote that are in view, if it's a callout. */
export const decorateCallout = (state, quote, { from, to }, looks, isActive, decorations) => {
  const callout = calloutAt(state, quote);
  if (!callout) return;
  const { colour } = looks.of(callout.type);
  for (let pos = Math.max(quote.from, from); pos <= Math.min(quote.to, to); ) {
    const line = state.doc.lineAt(pos);
    const first = line.from === callout.line.from;
    const cls = `cm-np-callout${first ? " cm-np-callout-title" : ""}`;
    decorations.push(Decoration.line({ class: cls, attributes: { style: `--np-callout: ${colour}` } }).range(line.from));
    pos = line.to + 1;
  }
  if (callout.from < from || isActive(callout.from)) return;
  const widget = new CalloutWidget(callout.type, !!callout.title, looks);
  decorations.push(Decoration.replace({ widget }).range(callout.from, callout.to));
};

/** How long typing has to stop before a diagram is drawn again. */
const TYPING_MS = 300;

class DiagramWidget extends WidgetType {
  /** `draw(element, source)` draws into an element, and resolves when it's done. */
  constructor(source, at, below, draw) {
    super();
    this.source = source;
    this.at = at;
    this.below = below;
    this.draw = draw;
  }

  eq(other) {
    return other.source === this.source && other.at === this.at && other.below === this.below;
  }

  toDOM(view) {
    const el = document.createElement("div");
    el.addEventListener("mousedown", (ev) => {
      if (ev.button || ev.target.closest("a")) return;
      ev.preventDefault();
      view.dispatch({ selection: { anchor: Number(el.dataset.at) }, scrollIntoView: true });
      view.focus();
    });
    this.show(el, view);
    return el;
  }

  // Kept while its source is typed in, so that the drawing doesn't flicker.
  updateDOM(el, view) {
    if (!el.classList.contains("cm-np-diagram")) return false;
    clearTimeout(el.npTimer);
    this.label(el);
    if (el.npSource !== this.source) el.npTimer = setTimeout(() => this.show(el, view), TYPING_MS);
    return true;
  }

  label(el) {
    // Not all of the class: drawing adds one of its own.
    el.classList.add("cm-np-diagram");
    el.classList.toggle("cm-np-below", this.below);
    el.dataset.at = this.at;
    el.title = this.below ? "" : "Click to edit the diagram";
  }

  show(el, view) {
    this.label(el);
    el.npSource = this.source;
    this.draw(el, this.source).then(() => view.requestMeasure());
  }

  destroy(el) {
    clearTimeout(el.npTimer);
  }

  ignoreEvent() {
    return true;
  }
}

/** A finished ```mermaid block, by whole lines, with its source and where that starts. */
const diagramIn = (state, node) => {
  const info = node.getChild("CodeInfo");
  if (!info || !/^mermaid(?![^\s])/i.test(state.sliceDoc(info.from, info.to))) return null;
  if (node.getChildren("CodeMark").length < 2) return null;
  const first = state.doc.lineAt(node.from);
  const last = state.doc.lineAt(node.to);
  const lead = state.sliceDoc(first.from, node.from);
  // One that starts on the line of a list's bullet stays as it is.
  if (!/^[\s>]*$/.test(lead)) return null;
  const quotes = lead.split(">").length - 1;
  const indent = /[^>]*$/.exec(lead)[0].replace(/^ /, quotes ? "" : " ").length;
  const lines = [];
  for (let n = first.number + 1; n < last.number; n++) {
    let { text } = state.doc.line(n);
    for (let i = 0; i < quotes; i++) text = text.replace(/^ {0,3}> ?/, "");
    lines.push(text.replace(new RegExp(`^[ \\t]{0,${indent}}`), ""));
  }
  const start = state.doc.line(Math.min(first.number + 1, last.number));
  const at = last.number > first.number + 1 ? start.to : first.to;
  return { from: first.from, to: last.to, source: lines.join("\n"), at };
};

const focusChanged = StateEffect.define();

export const diagrams = (draw) => {
  const build = (state, focused) => {
    const decorations = [];
    const drawn = [];
    syntaxTree(state).iterate({
      enter(node) {
        if (node.name !== "FencedCode") return undefined;
        const found = diagramIn(state, node.node);
        if (!found) return false;
        const { from, to, source, at } = found;
        // A selection over all of it takes it whole. One that ends in it needs the text.
        const inside =
          focused &&
          state.selection.ranges.some((range) =>
            range.empty ? range.head >= from && range.head <= to : range.from < to && range.to > from && (range.from > from || range.to < to),
          );
        const widget = new DiagramWidget(source, at, inside, draw);
        if (!inside) drawn.push({ from, to });
        decorations.push(
          inside
            ? Decoration.widget({ widget, block: true, side: 1 }).range(to)
            : Decoration.replace({ widget, block: true }).range(from, to),
        );
        return false;
      },
    });
    return { focused, drawn, decorations: Decoration.set(decorations) };
  };
  const field = StateField.define({
    create: (state) => build(state, false),
    update(value, tr) {
      let { focused } = value;
      for (const effect of tr.effects) if (effect.is(focusChanged)) focused = effect.value;
      return tr.docChanged || tr.selection || focused !== value.focused || syntaxTree(tr.startState) !== syntaxTree(tr.state)
        ? build(tr.state, focused)
        : value;
    },
    provide: (f) => EditorView.decorations.from(f, (value) => value.decorations),
  });
  /** Keys that would step over a diagram go into its source instead. */
  const into = (forward, next) => (view) => {
    const range = view.state.selection.main;
    if (!range.empty) return false;
    const to = next(view, range);
    const { drawn } = view.state.field(field);
    const found = forward
      ? drawn.find((d) => d.from > range.head && to >= d.from)
      : drawn.findLast((d) => d.to < range.head && to <= d.to);
    if (!found) return false;
    view.dispatch({ selection: { anchor: forward ? found.from : found.to }, scrollIntoView: true, userEvent: "select" });
    return true;
  };
  const byLine = (forward) => (view, range) => view.moveVertically(range, forward).head;
  const byChar = (forward) => (_view, range) => range.head + (forward ? 1 : -1);
  const keys = keymap.of([
    { key: "ArrowDown", run: into(true, byLine(true)) },
    { key: "ArrowUp", run: into(false, byLine(false)) },
    { key: "ArrowRight", run: into(true, byChar(true)) },
    { key: "ArrowLeft", run: into(false, byChar(false)) },
    { key: "Delete", run: into(true, byChar(true)) },
    { key: "Backspace", run: into(false, byChar(false)) },
  ]);
  return [field, keys, EditorView.focusChangeEffect.of((_state, focusing) => focusChanged.of(focusing))];
};
