/*
 * The bar above the editor: formatting buttons, and the switch between the
 * formatted view and plain Markdown. Buttons carry no data-action, which the
 * note element's own click handling would pick up.
 */

import { redo, undo } from "@codemirror/commands";
import * as commands from "./commands.js";

/** [id, label, mdi icon, command, shortcut key, whether it shows as pressed] */
const BUTTONS = [
  ["undo", "Undo", "undo", undo],
  ["redo", "Redo", "redo", redo],
  ["heading", "Heading", "format-header-pound", commands.cycleHeading, null, true],
  ["bold", "Bold", "format-bold", commands.toggleBold, "B", true],
  ["italic", "Italic", "format-italic", commands.toggleItalic, "I", true],
  ["strike", "Strikethrough", "format-strikethrough", commands.toggleStrike, null, true],
  ["code", "Inline code", "code-tags", commands.toggleCode, null, true],
  ["bullet", "Bullet list", "format-list-bulleted", commands.toggleBullet, null, true],
  ["ordered", "Numbered list", "format-list-numbered", commands.toggleOrdered, null, true],
  ["task", "Task list", "format-list-checks", commands.toggleTask, null, true],
  ["quote", "Quote", "format-quote-close", commands.toggleQuote, null, true],
  ["callout", "Callout", "message-alert-outline", commands.toggleCallout, null, true],
  ["codeblock", "Code block", "code-braces-box", commands.toggleCodeBlock],
  ["link", "Link", "link-variant", commands.insertLink, "K"],
  ["note", "Link a note", "file-link-outline", commands.insertNoteLink],
  ["picture", "Picture", "image-plus"],
  ["file", "Attach file", "paperclip"],
  ["table", "Table", "table-plus", commands.insertTable],
  ["diagram", "Diagram", "sitemap-outline", commands.insertDiagram],
  ["divider", "Divider", "minus", commands.insertDivider],
];

/** What the row offers instead while a picture is selected. */
const PICTURE_BUTTONS = [
  ["small", "Small", "size-s"],
  ["medium", "Medium", "size-m"],
  ["full", "Full size", "arrow-expand-horizontal"],
  ["up", "Move picture up", "arrow-up"],
  ["down", "Move picture down", "arrow-down"],
  ["delete", "Delete picture", "delete-outline"],
];

/** Blocks, which a table cell can't hold. */
const NOT_IN_CELL = new Set(["heading", "bullet", "ordered", "task", "quote", "callout", "codeblock", "table", "diagram", "divider"]);

const MODES = [
  ["formatted", "Formatted"],
  ["markdown", "Markdown"],
];

const CSS = `
  .cm-np-bar {
    position: sticky; top: var(--notes-vault-bar-top, 0px); z-index: 3; cursor: default;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: flex-end; gap: 4px 8px;
    padding: 4px 0; margin-bottom: 8px;
    border-bottom: 1px solid var(--divider-color);
    background: var(--card-background-color, var(--primary-background-color));
  }
  .cm-np-tools {
    display: flex; flex: 1 1 280px; min-width: 0; gap: 2px;
    overflow-x: auto; overscroll-behavior-x: contain; scrollbar-width: thin;
  }
  .cm-np-tools[hidden] { display: none; }
  /* More buttons that way. */
  .cm-np-tools.cm-np-more {
    -webkit-mask-image: linear-gradient(to right, #000 calc(100% - 36px), transparent);
    mask-image: linear-gradient(to right, #000 calc(100% - 36px), transparent);
  }
  .cm-np-bar button {
    flex: none; font: inherit; cursor: pointer; border: 0; background: transparent;
    color: var(--primary-text-color); -webkit-tap-highlight-color: transparent;
    touch-action: manipulation;
  }
  .cm-np-tools button {
    display: inline-flex; align-items: center; justify-content: center;
    width: 32px; height: 32px; padding: 0; border-radius: 6px; --mdc-icon-size: 20px;
  }
  /* These all fit on a phone, so that none has to be looked for. */
  .cm-np-tools.cm-np-for-picture button { flex: 0 1 42px; min-width: 30px; }
  .cm-np-tools button[hidden] { display: none; }
  .cm-np-tools button:disabled { opacity: 0.35; cursor: default; }
  .cm-np-tools button:not(:disabled):hover { background: var(--secondary-background-color); }
  .cm-np-tools button[aria-pressed="true"] {
    color: var(--primary-color);
    background: rgba(var(--rgb-primary-color, 3, 169, 244), 0.16);
  }
  .cm-np-bar button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: -2px; }
  .cm-np-modes {
    display: inline-flex; flex: none; overflow: hidden;
    border: 1px solid var(--divider-color); border-radius: 8px;
  }
  .cm-np-modes button { min-height: 28px; padding: 0 10px; font-size: var(--ha-font-size-s, 12px); }
  .cm-np-modes button[aria-pressed="true"] {
    background: var(--primary-color); color: var(--text-primary-color, white);
  }
  @media (pointer: coarse) {
    .cm-np-tools button { width: 42px; height: 42px; }
    .cm-np-modes button { min-height: 40px; padding: 0 14px; }
  }
`;

const button = (label, title) => {
  const el = document.createElement("button");
  el.type = "button";
  el.title = title;
  el.setAttribute("aria-label", label);
  return el;
};

/**
 * Builds the bar into `parent`. `getView(id)` is the editor a button acts on and
 * `refocus()` returns to it. `onPick(id)` picks a picture or a file to add, and
 * without it there are no buttons for that. `onArrange(action)` does something to the selected
 * picture. `onMode(mode)` fires when the switch is used.
 */
export function createToolbar({ parent, getView, refocus, onPick, onArrange, onMode }) {
  const mac = /Mac|iPhone|iPad/.test(navigator.platform);
  const bar = document.createElement("div");
  bar.className = "cm-np-bar";
  const style = document.createElement("style");
  style.textContent = CSS;
  const tools = document.createElement("div");
  tools.className = "cm-np-tools";
  tools.setAttribute("role", "toolbar");
  tools.setAttribute("aria-label", "Formatting");
  const modes = document.createElement("div");
  modes.className = "cm-np-modes";
  modes.setAttribute("role", "group");
  modes.setAttribute("aria-label", "Editor mode");

  // A press must not take focus from the text, or a phone's keyboard closes.
  // Only the mouse event: touch scrolling of the row is left alone.
  bar.addEventListener("mousedown", (ev) => ev.preventDefault());

  const buttons = BUTTONS.filter(([, , , command]) => command || onPick).map(([id, label, icon, command, key, toggle], i) => {
    const el = button(label, key ? `${label} (${mac ? "Cmd" : "Ctrl"}+${key})` : label);
    el.dataset.format = id;
    el.tabIndex = i ? -1 : 0;
    if (toggle) el.setAttribute("aria-pressed", "false");
    el.innerHTML = `<ha-icon icon="mdi:${icon}"></ha-icon>`;
    el.addEventListener("click", () => {
      if (!command) {
        onPick(id);
        return;
      }
      command(getView(id));
      refocus();
    });
    tools.append(el);
    return el;
  });

  const pictureButtons = PICTURE_BUTTONS.map(([action, label, icon]) => {
    const el = button(label, label);
    el.dataset.picture = action;
    el.tabIndex = -1;
    el.hidden = true;
    el.innerHTML = `<ha-icon icon="mdi:${icon}"></ha-icon>`;
    el.addEventListener("click", () => {
      const focused = el.matches(":focus");
      onArrange(action);
      // Gone with the picture: a keyboard goes on in the text.
      if (focused && el.hidden) refocus();
    });
    tools.append(el);
    return el;
  });
  const everything = [...buttons, ...pictureButtons];

  // One tab stop for the row; the arrow keys move along it.
  const rove = (to) => everything.forEach((el) => (el.tabIndex = el === to ? 0 : -1));
  tools.addEventListener("focusin", (ev) => rove(ev.target.closest("button")));
  tools.addEventListener("keydown", (ev) => {
    const shown = everything.filter((el) => !el.hidden);
    const at = shown.indexOf(ev.target.closest("button"));
    const to = {
      ArrowLeft: at - 1,
      ArrowRight: at + 1,
      Home: 0,
      End: shown.length - 1,
    }[ev.key];
    if (to === undefined || at < 0) return;
    ev.preventDefault();
    const next = shown[(to + shown.length) % shown.length];
    rove(next);
    next.focus();
  });

  const switches = MODES.map(([mode, label]) => {
    const el = button(label, mode === "formatted" ? "Formatted view" : "Markdown source");
    el.textContent = label;
    el.dataset.mode = mode;
    el.addEventListener("click", () => onMode(mode));
    modes.append(el);
    return el;
  });

  const hint = () =>
    tools.classList.toggle("cm-np-more", tools.scrollWidth - tools.clientWidth - Math.abs(tools.scrollLeft) > 4);
  tools.addEventListener("scroll", hint, { passive: true });
  new ResizeObserver(hint).observe(tools);

  bar.append(tools, modes);
  parent.append(style, bar);

  return {
    dom: bar,
    setMode(mode) {
      tools.hidden = mode !== "formatted";
      for (const el of switches) el.setAttribute("aria-pressed", String(el.dataset.mode === mode));
    },
    /** Light up the buttons that apply where the cursor is. */
    update(state, inCell = false, picture = null) {
      if (tools.hidden) return;
      tools.classList.toggle("cm-np-for-picture", !!picture);
      for (const el of pictureButtons) el.hidden = !picture;
      for (const el of buttons) el.hidden = !!picture && !["undo", "redo"].includes(el.dataset.format);
      if (everything.some((el) => el.hidden && el.tabIndex === 0)) rove(buttons[0]);
      hint();
      const on = commands.activeFormats(state);
      for (const el of buttons) {
        const id = el.dataset.format;
        el.disabled = inCell && NOT_IN_CELL.has(id);
        if (el.hasAttribute("aria-pressed")) el.setAttribute("aria-pressed", String(!!on[id]));
        if (id === "heading") {
          const icon = on.heading && on.heading <= 3 ? `format-header-${on.heading}` : "format-header-pound";
          el.firstChild.setAttribute("icon", `mdi:${icon}`);
        }
      }
    },
    destroy() {
      style.remove();
      bar.remove();
    },
  };
}
