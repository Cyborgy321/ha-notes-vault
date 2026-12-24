/*
 * The Notes Vault editor: CodeMirror 6 with an Obsidian-style live preview.
 *
 * Markdown is rendered where it is written. Headings are headings, emphasis is
 * emphasis, links and [[wikilinks]] are links, tasks are checkboxes. The syntax
 * comes back on the line the cursor is on, so it can be edited, and only there.
 * The other mode is the plain Markdown source, with none of that.
 *
 * Built into custom_components/notes_vault/frontend/editor.js by `npm run build`
 * and loaded by notes-vault.js the first time a note is edited, so pages that only
 * show notes never download it.
 */

import { autocompletion, completionStatus, closeBrackets, closeBracketsKeymap } from "@codemirror/autocomplete";
import { defaultKeymap, history, historyKeymap, redo } from "@codemirror/commands";
import {
  deleteMarkupBackward,
  insertNewlineContinueMarkup,
  markdownLanguage,
} from "@codemirror/lang-markdown";
import {
  HighlightStyle,
  Language,
  LanguageSupport,
  syntaxHighlighting,
  syntaxTree,
} from "@codemirror/language";
import { Compartment, EditorState, StateEffect } from "@codemirror/state";
import {
  Decoration,
  EditorView,
  ViewPlugin,
  WidgetType,
  keymap,
  placeholder,
} from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { insertLink, toggleBold, toggleItalic } from "./commands.js";
import {
  FileWidget,
  PICTURES,
  PictureWidget,
  createPictures,
  filesIn,
  isFile,
  isPicture,
  loadPicture,
  pictureWidth,
  solidPictures,
} from "./images.js";
import { decorateCallout, diagrams } from "./blocks.js";
import { arrangeTheme, createArrange, selectedPicture } from "./arrange.js";
import { redrawTables, tableEdit, tables } from "./table.js";
import { createToolbar } from "./toolbar.js";

const WIKILINK = /(!?)\[\[([^\]|#^\n]+)([#^][^\]|\n]*)?(?:\|([^\]\n]*))?\]\]/g;

/** Nodes whose text is code, where nothing else is rendered. */
const CODE_NODES = new Set(["InlineCode", "FencedCode", "CodeBlock", "CodeText"]);

/** Tells the live preview to rebuild, when link targets resolve differently. */
const refreshLinks = StateEffect.define();

const fileName = (path) => (path || "").split("/").pop().replace(/\.md$/, "");

/** False for a link that would run code when followed, whatever a note says. */
const isSafeHref = (href) => {
  try {
    return !["javascript:", "data:", "vbscript:"].includes(new URL(href, location.href).protocol);
  } catch (err) {
    return false;
  }
};

class LinkWidget extends WidgetType {
  constructor(label, href, { external = false, unresolved = false } = {}) {
    super();
    this.label = label;
    this.href = href;
    this.external = external;
    this.unresolved = unresolved;
  }

  eq(other) {
    return (
      other.label === this.label &&
      other.href === this.href &&
      other.unresolved === this.unresolved
    );
  }

  toDOM() {
    const el = document.createElement(this.href ? "a" : "span");
    el.className = `cm-np-link${this.unresolved ? " cm-np-unresolved" : ""}`;
    el.textContent = this.label;
    if (this.href) {
      el.setAttribute("href", this.href);
      if (this.external) {
        el.target = "_blank";
        el.rel = "noopener noreferrer";
      }
    }
    return el;
  }

  // Clicks go to the link, not to the editor: the note element follows it.
  ignoreEvent() {
    return true;
  }
}

class CheckboxWidget extends WidgetType {
  constructor(checked, pos) {
    super();
    this.checked = checked;
    this.pos = pos;
  }

  eq(other) {
    return other.checked === this.checked && other.pos === this.pos;
  }

  toDOM(view) {
    const box = document.createElement("input");
    box.type = "checkbox";
    box.className = "cm-np-task";
    box.setAttribute("aria-label", "Task done");
    this.updateDOM(box);
    // Pressing it mustn't take focus from the text.
    box.addEventListener("mousedown", (ev) => ev.preventDefault());
    // Enter as well as Space, which a checkbox turns into a click by itself.
    box.addEventListener("keydown", (ev) => {
      if (ev.key !== "Enter") return;
      ev.preventDefault();
      box.click();
    });
    box.addEventListener("click", () => {
      const pos = Number(box.dataset.pos);
      view.dispatch({
        changes: { from: pos + 1, to: pos + 2, insert: box.checked ? "x" : " " },
        userEvent: "input.task",
      });
    });
    return box;
  }

  // The same element is kept when it's ticked, so keyboard focus stays on it.
  updateDOM(box) {
    box.checked = this.checked;
    box.dataset.pos = this.pos;
    return true;
  }

  // The checkbox toggles itself; the editor mustn't also move the cursor onto it,
  // which would swap it back to `[ ]` mid-click.
  ignoreEvent() {
    return true;
  }
}

class BulletWidget extends WidgetType {
  eq() {
    return true;
  }

  toDOM() {
    const el = document.createElement("span");
    el.className = "cm-np-bullet";
    el.textContent = "•";
    return el;
  }
}

class RuleWidget extends WidgetType {
  eq() {
    return true;
  }

  toDOM() {
    const el = document.createElement("span");
    el.className = "cm-np-rule";
    return el;
  }
}

const hide = Decoration.replace({});

/** Line numbers the cursor or selection touches, where the syntax shows. */
const activeLines = (view) => {
  const lines = new Set();
  if (!view.hasFocus) return lines;
  for (const range of view.state.selection.ranges) {
    const first = view.state.doc.lineAt(range.from).number;
    const last = view.state.doc.lineAt(range.to).number;
    for (let n = first; n <= last; n++) lines.add(n);
  }
  return lines;
};

const buildDecorations = (view, resolveLink, drawPicture, drawFile, looks) => {
  const { state } = view;
  const doc = state.doc;
  const active = activeLines(view);
  const isActive = (pos) => active.has(doc.lineAt(pos).number);
  const decorations = [];
  const lineClass = (pos, cls) =>
    decorations.push(Decoration.line({ class: cls }).range(doc.lineAt(pos).from));
  const code = [];

  for (const { from, to } of view.visibleRanges) {
    syntaxTree(state).iterate({
      from,
      to,
      enter: (node) => {
        const name = node.name;
        if (CODE_NODES.has(name)) code.push([node.from, node.to]);

        const heading = /^(?:ATX|Setext)Heading(\d)$/.exec(name);
        if (heading) {
          lineClass(node.from, `cm-np-h cm-np-h${heading[1]}`);
          return;
        }
        switch (name) {
          case "HeaderMark": {
            if (isActive(node.from)) return;
            // The marks of an ATX heading, and the space after the opening ones.
            const next = doc.sliceString(node.to, node.to + 1);
            decorations.push(hide.range(node.from, next === " " ? node.to + 1 : node.to));
            return;
          }
          case "EmphasisMark":
          case "StrikethroughMark":
          case "CodeMark": {
            if (node.node.parent?.name === "FencedCode") return;
            if (!isActive(node.from)) decorations.push(hide.range(node.from, node.to));
            return;
          }
          case "Blockquote":
            if (looks) decorateCallout(state, node, { from, to }, looks, isActive, decorations);
            return;
          case "QuoteMark": {
            lineClass(node.from, "cm-np-quote");
            if (isActive(node.from)) return;
            const next = doc.sliceString(node.to, node.to + 1);
            decorations.push(hide.range(node.from, next === " " ? node.to + 1 : node.to));
            return;
          }
          case "ListMark": {
            if (isActive(node.from)) return;
            const parent = node.node.parent?.parent?.name;
            const item = node.node.parent;
            // A task shows its checkbox instead of a bullet.
            if (item?.getChild("Task")) {
              const next = doc.sliceString(node.to, node.to + 1);
              decorations.push(hide.range(node.from, next === " " ? node.to + 1 : node.to));
            } else if (parent === "BulletList") {
              decorations.push(
                Decoration.replace({ widget: new BulletWidget() }).range(node.from, node.to),
              );
            }
            return;
          }
          case "TaskMarker": {
            const checked = /x/i.test(doc.sliceString(node.from, node.to));
            if (checked) {
              const line = doc.lineAt(node.from);
              decorations.push(
                Decoration.mark({ class: "cm-np-done" }).range(node.to, line.to),
              );
            }
            if (isActive(node.from)) return;
            decorations.push(
              Decoration.replace({ widget: new CheckboxWidget(checked, node.from) }).range(
                node.from,
                node.to,
              ),
            );
            return;
          }
          case "HorizontalRule": {
            if (isActive(node.from)) return;
            decorations.push(
              Decoration.replace({ widget: new RuleWidget() }).range(node.from, node.to),
            );
            return;
          }
          case "FencedCode": {
            for (let pos = node.from; pos <= node.to; ) {
              const line = doc.lineAt(pos);
              lineClass(line.from, "cm-np-codeblock");
              pos = line.to + 1;
            }
            return false;
          }
          case "Link": {
            if (isActive(node.from)) return;
            const text = doc.sliceString(node.from, node.to);
            const match = /^\[([^\]]*)\]\(\s*<?([^)\s>]+)>?(?:\s+"[^"]*")?\s*\)$/.exec(text);
            if (!match) return;
            decorations.push(
              Decoration.replace({
                widget: new LinkWidget(match[1] || match[2], isSafeHref(match[2]) ? match[2] : null, {
                  external: /^[a-z][a-z0-9+.-]*:/i.test(match[2]),
                }),
              }).range(node.from, node.to),
            );
            return false;
          }
          default:
            return undefined;
        }
      },
    });

    // Wikilinks aren't CommonMark, so they're found by pattern, outside code.
    const text = doc.sliceString(from, to);
    for (const match of text.matchAll(WIKILINK)) {
      const start = from + match.index;
      const end = start + match[0].length;
      if (code.some(([a, b]) => start < b && end > a)) continue;
      const target = match[2].trim();
      if (match[1] && isPicture(target)) {
        // Drawn on the line being edited too: there are buttons for what its text says.
        const { main } = state.selection;
        const widget = drawPicture(target, pictureWidth(match[4]), main.from === start && main.to === end);
        decorations.push(Decoration.replace({ widget }).range(start, end));
        continue;
      }
      if (match[1] && isFile(target)) {
        const widget = new FileWidget(target, match[4] || target, drawFile);
        decorations.push(Decoration.replace({ widget }).range(start, end));
        continue;
      }
      if (isActive(start) || isActive(end)) {
        decorations.push(Decoration.mark({ class: "cm-np-wikisource" }).range(start, end));
        continue;
      }
      const resolved = resolveLink?.(target) || null;
      const label = match[4] || resolved?.label || fileName(target);
      decorations.push(
        Decoration.replace({
          widget: new LinkWidget(match[1] ? `🖼 ${label}` : label, resolved?.href || null, {
            unresolved: !resolved?.exists,
          }),
        }).range(start, end),
      );
    }
  }
  return Decoration.set(decorations, true);
};

/**
 * `drawPicture(name, width, selected)` is the widget for a picture, and
 * `drawFile(link, name, label)` fills in the link that shows a file. `looks` says
 * what kinds of callout look like.
 */
const livePreview = (resolveLink, drawPicture, drawFile, looks) =>
  ViewPlugin.fromClass(
    class {
      constructor(view) {
        this.decorations = buildDecorations(view, resolveLink, drawPicture, drawFile, looks);
      }

      update(update) {
        if (
          update.docChanged ||
          update.selectionSet ||
          update.viewportChanged ||
          update.focusChanged ||
          update.transactions.some((tr) => tr.effects.some((e) => e.is(refreshLinks))) ||
          syntaxTree(update.startState) !== syntaxTree(update.state)
        ) {
          this.decorations = buildDecorations(update.view, resolveLink, drawPicture, drawFile, looks);
        }
      }
    },
    { decorations: (plugin) => plugin.decorations },
  );

const escapeHtml = (text) =>
  text.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

/** Emphasis in text that is already escaped. */
const emphasise = (html) =>
  html
    .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
    .replace(/__([^_]+)__/g, "<strong>$1</strong>")
    .replace(/(^|[^*])\*([^*]+)\*/g, "$1<em>$2</em>")
    .replace(/(^|\W)_([^_\s](?:[^_]*[^_\s])?)_(?!\w)/g, "$1<em>$2</em>")
    .replace(/~~([^~]+)~~/g, "<s>$1</s>");

/**
 * Inline Markdown inside a table cell: emphasis, code, links and wikilinks.
 * Links are matched in the raw text, so a target with `&` or a quote in it still
 * resolves, and everything put into the HTML is escaped, once.
 */
const renderInline = (text, resolveLink) => {
  // Finished pieces are set aside, out of reach of the later patterns.
  const done = [];
  let nth = 0;
  const keep = (html) => `\u0000${done.push(html) - 1}\u0000`;
  const format = (raw) =>
    emphasise(escapeHtml(raw.replace(/\\([!-/:-@[-`{-~])/g, (_m, char) => keep(escapeHtml(char)))));
  const raw = text
    .replaceAll("\u0000", "")
    .replace(/`([^`]+)`/g, (_m, inner) => keep(`<code>${escapeHtml(inner)}</code>`))
    .replace(/!\[\[([^\]|]+)(?:\|([^\]]*))?\]\]/g, (match, target, label) => {
      const name = target.trim();
      if (isFile(name)) {
        return keep(`<a class="cm-np-file" data-file="${name}">${escapeHtml(label || name)}</a>`);
      }
      if (!isPicture(name)) return match;
      const width = pictureWidth(label);
      return keep(`<img alt="Picture" draggable="false" data-nth="${nth++}" data-picture="${escapeHtml(target.trim())}"${width ? ` width="${width}"` : ""}>`);
    })
    .replace(/\[\[([^\]|#^]+)(?:[#^][^\]|]*)?(?:\|([^\]]*))?\]\]/g, (_m, target, label) => {
      const resolved = resolveLink?.(target.trim()) || null;
      const shown = format(label || resolved?.label || fileName(target));
      const cls = `cm-np-link${resolved?.exists ? "" : " cm-np-unresolved"}`;
      return keep(
        resolved?.href
          ? `<a class="${cls}" href="${escapeHtml(resolved.href)}">${shown}</a>`
          : `<span class="${cls}">${shown}</span>`,
      );
    })
    // An address holding a finished piece would get HTML inside its attribute.
    .replace(/\[([^\]]+)\]\(([^)\s\u0000]+)\)/g, (_m, label, href) => {
      if (!/^(https?:|\/|#)/.test(href)) return keep(format(label));
      const external = /^https?:/.test(href) ? ' target="_blank" rel="noopener noreferrer"' : "";
      return keep(`<a class="cm-np-link" href="${escapeHtml(href)}"${external}>${format(label)}</a>`);
    });
  const restore = (html) => html.replace(/\u0000(\d+)\u0000/g, (_m, i) => restore(done[Number(i)]));
  return restore(format(raw).replace(/\n/g, "<br>"));
};

/** Markdown for a table cell, which holds no blocks: `# 1` and `- x` are just text. */
const cellLanguage = new Language(
  markdownLanguage.data,
  markdownLanguage.parser.configure({
    remove: [
      "LinkReference",
      "IndentedCode",
      "FencedCode",
      "Blockquote",
      "HorizontalRule",
      "BulletList",
      "OrderedList",
      "ATXHeading",
      "HTMLBlock",
      "SetextHeading",
      "Table",
      "TaskList",
    ],
  }),
  [],
  "markdown-cell",
);

/** Markdown styling that holds whether or not the syntax is showing. */
const highlight = HighlightStyle.define([
  { tag: tags.strong, fontWeight: "bold" },
  { tag: tags.emphasis, fontStyle: "italic" },
  { tag: tags.strikethrough, textDecoration: "line-through" },
  { tag: tags.monospace, fontFamily: "var(--ha-font-family-code, monospace)", fontSize: "0.9em" },
  { tag: tags.link, color: "var(--primary-color)" },
  { tag: tags.url, color: "var(--secondary-text-color)" },
  { tag: tags.processingInstruction, color: "var(--secondary-text-color)" },
]);

/** Home Assistant's own theme variables, so the editor looks like the rest of it. */
const theme = EditorView.theme({
  "&": {
    color: "var(--primary-text-color)",
    backgroundColor: "transparent",
    fontSize: "var(--ha-font-size-m, 14px)",
  },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": {
    fontFamily: "var(--ha-font-family-body, inherit)",
    lineHeight: "1.6",
  },
  ".cm-content": { padding: "0", minWidth: "0", caretColor: "var(--primary-color)" },
  ".cm-line": { padding: "0" },
  ".cm-cursor": { borderLeftColor: "var(--primary-color)" },
  "&.cm-focused .cm-selectionBackground, .cm-selectionBackground, ::selection": {
    backgroundColor: "rgba(var(--rgb-primary-color, 3, 169, 244), 0.25) !important",
  },
  ".cm-placeholder": { color: "var(--secondary-text-color)" },
  ".cm-np-h": { fontWeight: "bold", lineHeight: "1.3" },
  ".cm-np-h1": { fontSize: "1.6em", paddingTop: "0.4em !important" },
  ".cm-np-h2": { fontSize: "1.35em", paddingTop: "0.35em !important" },
  ".cm-np-h3": { fontSize: "1.15em", paddingTop: "0.3em !important" },
  ".cm-np-h4, .cm-np-h5, .cm-np-h6": { fontSize: "1em" },
  ".cm-np-quote": {
    borderLeft: "3px solid var(--divider-color)",
    paddingLeft: "12px !important",
    color: "var(--secondary-text-color)",
  },
  ".cm-np-callout": {
    borderLeftColor: "var(--np-callout)",
    backgroundColor: "color-mix(in srgb, var(--np-callout) 10%, transparent)",
    color: "inherit",
  },
  ".cm-np-callout-title": { fontWeight: "bold" },
  ".cm-np-callout-icon": {
    position: "relative",
    display: "inline-block",
    width: "20px",
    height: "20px",
    marginInlineEnd: "8px",
    verticalAlign: "text-bottom",
    color: "var(--np-callout)",
  },
  ".cm-np-callout-icon svg": { width: "100%", height: "100%", fill: "currentColor" },
  ".cm-np-callout-icon select": {
    position: "absolute",
    inset: "-4px",
    width: "calc(100% + 8px)",
    height: "calc(100% + 8px)",
    margin: "0",
    padding: "0",
    border: "0",
    opacity: "0",
    fontSize: "16px",
    cursor: "pointer",
  },
  ".cm-np-callout-icon:focus-within": { outline: "2px solid var(--primary-color)", borderRadius: "4px" },
  // Its own margin box, so that the editor can measure how high it is.
  ".cm-np-diagram": { padding: "8px 0", cursor: "pointer" },
  ".cm-np-diagram.cm-np-below": { borderBottom: "1px solid var(--divider-color)" },
  ".cm-np-codeblock": {
    fontFamily: "var(--ha-font-family-code, monospace)",
    fontSize: "0.9em",
    backgroundColor: "var(--code-editor-background-color, var(--secondary-background-color))",
    padding: "0 8px !important",
  },
  ".cm-np-link": {
    color: "var(--primary-color)",
    textDecoration: "none",
    cursor: "pointer",
  },
  ".cm-np-link:hover": { textDecoration: "underline" },
  ".cm-np-unresolved": { opacity: "0.7" },
  ".cm-np-wikisource": { color: "var(--primary-color)" },
  ".cm-np-bullet": { color: "var(--secondary-text-color)", padding: "0 4px" },
  ".cm-np-task": { margin: "0 6px 0 0", verticalAlign: "middle", cursor: "pointer" },
  ".cm-np-done": { color: "var(--secondary-text-color)", textDecoration: "line-through" },
  ".cm-np-rule": {
    display: "inline-block",
    width: "100%",
    borderTop: "1px solid var(--divider-color)",
    verticalAlign: "middle",
  },
  // Plain source, symbols and all, lines up best in a fixed-width font.
  "&.cm-np-source .cm-scroller": { fontFamily: "var(--ha-font-family-code, monospace)" },
  ".cm-np-table": {
    display: "flex",
    flexDirection: "column",
    // A wide table scrolls by itself, and doesn't stretch the note.
    minWidth: "0",
    contain: "inline-size",
    padding: "4px 0",
    outline: "none",
    userSelect: "text",
    "-webkit-user-select": "text",
    cursor: "text",
  },
  ".cm-np-table-scroll": { overflowX: "auto", overflowY: "hidden" },
  ".cm-np-table-bar": { display: "flex", gap: "2px", paddingTop: "4px", userSelect: "none" },
  ".cm-np-table-bar[hidden]": { display: "none" },
  ".cm-np-table-bar button": {
    display: "inline-flex",
    alignItems: "center",
    justifyContent: "center",
    width: "32px",
    height: "32px",
    padding: "0",
    border: "0",
    borderRadius: "6px",
    background: "transparent",
    color: "var(--secondary-text-color)",
    cursor: "pointer",
    "--mdc-icon-size": "20px",
  },
  ".cm-np-table-bar button:hover": { background: "var(--secondary-background-color)" },
  ".cm-np-table-bar button:disabled": { opacity: "0.4", cursor: "default" },
  ".cm-np-table-bar button:focus-visible": { outline: "2px solid var(--primary-color)" },
  // The editor wraps lines anywhere, which would squeeze cells to a letter wide;
  // a table wraps at words and scrolls sideways when it doesn't fit.
  ".cm-np-table table": {
    borderCollapse: "collapse",
    fontSize: "0.95em",
    whiteSpace: "normal",
    wordBreak: "normal",
    overflowWrap: "normal",
  },
  ".cm-np-table th, .cm-np-table td": {
    border: "1px solid var(--divider-color)",
    padding: "4px 10px",
    textAlign: "left",
    verticalAlign: "top",
    minWidth: "2.5em",
    height: "1.6em",
  },
  ".cm-np-table .cm-np-editing": {
    outline: "2px solid var(--primary-color)",
    outlineOffset: "-2px",
  },
  ".cm-np-table .cm-editor": { fontSize: "inherit" },
  ".cm-np-table .cm-scroller": { overflow: "visible", lineHeight: "inherit", fontFamily: "inherit" },
  ".cm-np-table .cm-content": { whiteSpace: "pre-wrap", wordBreak: "normal", overflowWrap: "normal" },
  ".cm-np-picture": { display: "inline-block", maxWidth: "100%", verticalAlign: "top" },
  ".cm-np-picture img, .cm-np-table img": {
    maxWidth: "100%",
    height: "auto",
    borderRadius: "4px",
    verticalAlign: "top",
  },
  // A column would otherwise be squeezed to make a picture in it fit.
  ".cm-np-table .cm-np-picture, .cm-np-table img[width]": { maxWidth: "none" },
  ".cm-np-table img:not([width])": { maxWidth: "320px" },
  ".cm-np-uploading, .cm-np-missing": {
    color: "var(--secondary-text-color)",
    fontStyle: "italic",
    padding: "0 4px",
  },
  ".cm-np-cancel": {
    font: "inherit",
    fontStyle: "normal",
    marginInlineStart: "8px",
    padding: "2px 8px",
    border: "1px solid var(--divider-color)",
    borderRadius: "6px",
    background: "transparent",
    color: "var(--primary-color)",
    cursor: "pointer",
  },
  ".cm-np-table th": {
    fontWeight: "bold",
    backgroundColor: "var(--secondary-background-color)",
  },
  ".cm-np-table code": {
    fontFamily: "var(--ha-font-family-code, monospace)",
    fontSize: "0.9em",
  },
  ".cm-tooltip": {
    border: "1px solid var(--divider-color)",
    backgroundColor: "var(--card-background-color, var(--primary-background-color))",
    color: "var(--primary-text-color)",
  },
  ".cm-tooltip.cm-tooltip-autocomplete > ul": {
    fontFamily: "var(--ha-font-family-body, inherit)",
    maxWidth: "min(480px, 90vw)",
  },
  // Wrapped, since the folder at the end is what tells two notes of a name apart.
  ".cm-tooltip.cm-tooltip-autocomplete > ul > li": {
    padding: "4px 8px",
    whiteSpace: "normal",
    overflowWrap: "anywhere",
  },
  ".cm-completionMatchedText": { textDecoration: "none", fontWeight: "bold" },
  ".cm-tooltip-autocomplete ul li[aria-selected]": {
    backgroundColor: "var(--primary-color)",
    color: "var(--text-primary-color, white)",
  },
  ".cm-completionDetail": { color: "var(--secondary-text-color)", marginLeft: "8px" },
  "li[aria-selected] .cm-completionDetail": { color: "inherit" },
  // Last, to win over the sizes above.
  "@media (pointer: coarse)": {
    ".cm-np-table-bar button": { width: "42px", height: "42px" },
    ".cm-np-task": { width: "20px", height: "20px" },
    ".cm-np-cancel": { padding: "8px 14px" },
    ".cm-tooltip.cm-tooltip-autocomplete > ul > li": { padding: "11px 12px" },
  },
});

/** Offer notes to link to after `[[`, inserting a link Obsidian understands. */
const wikilinkCompletion = (listNotes) => async (context) => {
  const before = context.matchBefore(/\[\[[^\]|#\n]*$/);
  if (!before) return null;
  const notes = (await listNotes?.()) || [];
  // The typed text, matched as typed: fuzzy matching offers every note whose
  // name happens to contain the same letters in order.
  const query = before.text.slice(2).toLowerCase();
  const matches = notes
    .map((note) => {
      const name = (note.label || note.target).toLowerCase();
      const rank = name.startsWith(query) ? 0 : name.includes(query) ? 1 : note.target.toLowerCase().includes(query) ? 2 : -1;
      return { note, rank };
    })
    .filter(({ rank }) => rank >= 0)
    .sort((a, b) => a.rank - b.rank || (a.note.label || "").localeCompare(b.note.label || ""))
    .slice(0, 50)
    .map(({ note }) => note);
  return {
    from: before.from + 2,
    filter: false,
    options: matches.map((note) => {
      const target = note.target;
      const alias = note.label && note.label !== target ? `|${note.label}` : "";
      return {
        label: note.label || target,
        detail: note.detail,
        // Typing [[ may already have closed the link with ]]. Either way the link
        // ends up closed and the cursor after it, ready to keep writing.
        apply: (view, _completion, from, to) => {
          const insert = `${target}${alias}]]`;
          const end = view.state.sliceDoc(to, to + 2) === "]]" ? to + 2 : to;
          view.dispatch({
            changes: { from, to: end, insert },
            selection: { anchor: from + insert.length },
            userEvent: "input.complete",
          });
        },
      };
    }),
  };
};

/**
 * Create an editor in `parent`, with its toolbar above it.
 *
 * `resolveLink(target)` returns `{href, label, exists}` for a wikilink target, or
 * null. `listNotes()` resolves to `[{target, label, detail}]` for completion.
 * `onChange(text)` fires on every edit. `root` is the shadow root the editor lives
 * in, which CodeMirror needs to put its styles where they apply. `mode` is
 * "formatted" or "markdown", and `onModeChange(mode)` fires when the user
 * switches, not when `setMode` is called. `uploadImage(file)` stores a picture and
 * resolves to its name, `imageUrl(name)` to its address. `attachFile(file, options)`
 * stores any other file, and `drawFile(link, name, label)` makes a link into the box
 * that shows it. `drawDiagram(element, source)` draws a Mermaid diagram, and `looks`
 * says what kinds of callout there are. `onError(message)` tells the user what went wrong with one.
 */
export function createEditor({
  parent,
  root,
  doc = "",
  resolveLink,
  listNotes,
  onChange,
  hint,
  mode = "formatted",
  onModeChange,
  uploadImage,
  imageUrl,
  attachFile,
  drawFile,
  drawDiagram,
  looks,
  onError,
}) {
  const known = (value) => (value === "markdown" ? "markdown" : "formatted");
  let current = known(mode);
  let view;
  /** The editor of the table cell being edited, if one is. */
  let cell = null;

  const pictures = createPictures({ upload: uploadImage, attach: attachFile, onError, getView: () => view });

  const arrange = createArrange({ getView: () => view, getCell: () => cell });
  const preview = [
    livePreview(resolveLink, (name, width, selected) => new PictureWidget(name, width, selected, imageUrl, arrange), drawFile, looks),
    solidPictures,
    arrange.extension,
    arrangeTheme,
  ];
  const updateToolbar = () => {
    const { state } = cell || view;
    toolbar?.update(state, !!cell, selectedPicture(state));
  };

  /** What writing is like anywhere, the note and a table cell alike. */
  const writing = (language) => [
    closeBrackets(),
    // The language alone: markdown() also bundles the HTML, CSS and JavaScript
    // parsers for code embedded in notes, three times the size of the rest.
    new LanguageSupport(language),
    syntaxHighlighting(highlight),
    autocompletion({ override: [wikilinkCompletion(listNotes)], icons: false }),
    keymap.of([
      // Ahead of the defaults, which have their own use for Mod-i.
      { key: "Mod-b", run: toggleBold, preventDefault: true },
      { key: "Mod-i", run: toggleItalic, preventDefault: true },
      { key: "Mod-k", run: insertLink, preventDefault: true },
    ]),
    EditorView.lineWrapping,
    theme,
  ];

  // Keeps the cursor from scrolling in under the sticky bar.
  const scrollMargins = EditorView.scrollMargins.of(() => ({ top: toolbar.dom.offsetHeight }));

  const modes = {
    formatted: [
      preview,
      drawDiagram ? diagrams(drawDiagram) : [],
      tables({
        renderInline: (text) => renderInline(text, resolveLink),
        hydrate: (element, onResize) => {
          for (const img of element.querySelectorAll("img[data-picture]")) {
            loadPicture(img, img.dataset.picture, imageUrl, onResize);
          }
          for (const link of element.querySelectorAll("a[data-file]")) {
            drawFile?.(link, link.dataset.file, link.textContent);
          }
        },
        cellExtensions: (addToCell) => [
          // Not with the list of notes open: it takes a cell, which the margin is
          // larger than, for one that's out of sight and hides.
          EditorView.scrollMargins.of((view) =>
            completionStatus(view.state) === "active" ? null : { top: toolbar.dom.offsetHeight },
          ),
          writing(cellLanguage),
          preview,
          pictures.cellExtension(addToCell),
          keymap.of([...closeBracketsKeymap, ...defaultKeymap]),
        ],
        addFiles: pictures.add,
        pressPicture: arrange.pressInCell,
        onCell: (active) => {
          cell = active;
          updateToolbar();
        },
        // Whether a cell that went away took the cursor with it.
        lostFocus: () => !root.activeElement || view.hasFocus,
      }),
    ],
    markdown: EditorView.editorAttributes.of({ class: "cm-np-source" }),
  };
  const modeSlot = new Compartment();

  const setMode = (value) => {
    if (known(value) === current) return;
    current = known(value);
    const hadFocus = !!cell;
    const table = cell?.dom.closest(".cm-np-table")?.npTable;
    // On from the same place in the text. The note's own cursor is where the cell starts.
    if (table) view.dispatch({ selection: { anchor: table.cursor() }, annotations: tableEdit.of(true) });
    view.dispatch({ effects: modeSlot.reconfigure(modes[current]) });
    if (hadFocus) view.focus();
    toolbar.setMode(current);
    updateToolbar();
  };
  /** Pick from the device, for a phone or anyone who'd rather not drag. */
  const pick = (kind) => {
    const asFiles = kind === "file";
    const active = cell;
    const table = active?.dom.closest(".cm-np-table")?.npTable;
    const { head } = (active || view).state.selection.main;
    const input = document.createElement("input");
    input.type = "file";
    if (!asFiles) input.accept = PICTURES;
    input.multiple = true;
    input.hidden = true;
    const pos = table ? table.cursor() : head;
    input.addEventListener("change", () => {
      if (table) table.addAt([...input.files], pos, asFiles);
      else pictures.add([...input.files], pos, false, asFiles);
      input.remove();
    });
    input.addEventListener("cancel", () => input.remove());
    toolbar.dom.append(input);
    input.click();
  };

  const toolbar = createToolbar({
    parent,
    getView: (id) => (cell && id !== "undo" && id !== "redo" ? cell : view),
    refocus: () => (cell || view).focus(),
    onPick: uploadImage && attachFile && pick,
    onArrange: arrange.act,
    onMode: (value) => {
      if (value === current) return;
      setMode(value);
      onModeChange?.(value);
    },
  });

  view = new EditorView({
    parent,
    root,
    state: EditorState.create({
      doc,
      extensions: [
        history(),
        writing(markdownLanguage),
        pictures.extension,
        modeSlot.of(modes[current]),
        keymap.of([
          // Enter continues a list or a quote, Backspace takes the marker away.
          { key: "Enter", run: insertNewlineContinueMarkup },
          { key: "Backspace", run: deleteMarkupBackward },
          ...closeBracketsKeymap,
          ...defaultKeymap,
          ...historyKeymap,
          // On Windows that only has Ctrl+Y.
          { key: "Mod-Shift-z", run: redo, preventDefault: true },
        ]),
        scrollMargins,
        placeholder(hint || ""),
        EditorView.updateListener.of((update) => {
          if (update.docChanged) onChange?.(update.state.doc.toString());
          if (!cell && (update.docChanged || update.selectionSet)) toolbar.update(update.state, false, selectedPicture(update.state));
        }),
      ],
    }),
  });
  toolbar.setMode(current);
  updateToolbar();

  /** On to the end of the note, on a line of its own if it ends in a table. */
  const focusEnd = () => {
    const end = view.state.doc.length;
    const last = [...view.contentDOM.querySelectorAll(".cm-np-table")].map((dom) => dom.npTable).find((t) => t?.model.to === end);
    if (last) {
      last.leave(true);
      return;
    }
    view.focus();
    view.dispatch({ selection: { anchor: end } });
  };

  // A file dropped beside the text goes to the end, rather than opening in place
  // of Home Assistant, which is what a browser does with it otherwise.
  const over = (ev) => ev.dataTransfer?.types.includes("Files") && ev.preventDefault();
  const drop = (ev) => {
    if (ev.defaultPrevented || !ev.dataTransfer?.files.length) return;
    ev.preventDefault();
    focusEnd();
    pictures.add(filesIn(ev.dataTransfer), view.state.doc.length);
  };
  parent.addEventListener("dragover", over);
  parent.addEventListener("drop", drop);

  return {
    view,
    get hasFocus() {
      return view.hasFocus || !!cell?.hasFocus;
    },
    /** Whether a table cell or a picture is in use, which Escape leaves first. */
    get inPart() {
      return !!cell || (current === "formatted" && view.hasFocus && !!selectedPicture(view.state));
    },
    get uploading() {
      return pictures.busy;
    },
    /** Resolves once pictures and files on their way are in the text. */
    settled: () => pictures.settled(),
    getValue: () => view.state.doc.toString(),
    /** Replace the text, keeping the cursor where it was as far as possible. */
    setValue(text) {
      const cursor = Math.min(view.state.selection.main.head, text.length);
      view.dispatch({
        changes: { from: 0, to: view.state.doc.length, insert: text },
        selection: { anchor: cursor },
      });
    },
    /** Re-render links, after their targets resolved differently. */
    refreshLinks: () => view.dispatch({ effects: [refreshLinks.of(null), redrawTables.of(null)] }),
    setMode,
    focus: () => (cell || view).focus(),
    focusEnd,
    destroy() {
      pictures.close();
      arrange.destroy();
      parent.removeEventListener("dragover", over);
      parent.removeEventListener("drop", drop);
      view.destroy();
      toolbar.destroy();
    },
  };
}
