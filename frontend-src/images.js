/*
 * Pictures and files in the editor: pasting, dropping and picking them, and showing
 * the ones a note holds. A picture is written as `![[name.png]]`, the way Obsidian
 * does, and any other file as `![[name.pdf|What it was called.pdf]]`.
 */

import { syntaxTree } from "@codemirror/language";
import { RangeSet, StateEffect, StateField } from "@codemirror/state";
import { Decoration, EditorView, WidgetType, dropCursor } from "@codemirror/view";
import { tableEdit } from "./table.js";

/** The formats Home Assistant's side takes, and every browser shows. */
export const PICTURES = "image/png,image/jpeg,image/gif,image/webp,image/avif";

/** The names pictures are stored under. Any other embed is one of Obsidian's own. */
const NAME = /^[a-z0-9-]+-[0-9a-f]{10}\.(?:png|jpg|gif|webp|avif)$/;
export const isPicture = (target) => NAME.test(target);

/** Larger ones are attached as files, which have more room. */
const LARGEST_PICTURE = 25 * 1024 * 1024;

/** The names files are stored under: a longer hash, so a picture can be one too. */
const FILE = /^[a-z0-9-]+-[0-9a-f]{16}(?:\.[a-z0-9]{1,10})?$/;
export const isFile = (target) => FILE.test(target);

/** What a file is called, without what would end or change the link it's put in. */
const fileLabel = (name) => [...name.replace(/[[\]|\\`<>^#\s]+/g, " ").trim()].slice(0, 150).join("") || "File";

/** The width in `![[name.png|300]]`, which can follow a caption: `|Fuse box|300`. */
export const pictureWidth = (label) => /(?:^|\|)(\d{1,4})(?:x\d+)?$/.exec(label || "")?.[1] || "";

/** Whether a place in the text is code, where a picture's text is only that. */
export const isCode = (state, pos) => {
  for (let node = syntaxTree(state).resolveInner(pos, 1); node; node = node.parent) {
    if (/Code(?!Mark)/.test(node.name)) return true;
  }
  return false;
};

/** Whether a place is in a table's text, as it is with the plain Markdown shown. */
const isInTable = (state, pos) => {
  for (let node = syntaxTree(state).resolveInner(pos, -1); node; node = node.parent) {
    if (node.name === "Table") return true;
  }
  return false;
};

/** The start of a line that something put before it would turn into plain text. */
const OPENS_BLOCK = /^(?:#{1,6}[ \t]|`{3}|~{3}|>|[-+*][ \t]|\d+[.)][ \t]|\||([-*_])(?:[ \t]*\1){2,}[ \t]*$)/;

/**
 * Where to put something so that it doesn't break the block a position is in, or at
 * the start of: `{at, before, after}`, with the line breaks it takes.
 */
const clearOf = (state, start) => {
  const { doc } = state;
  const line = doc.lineAt(start);
  const lead = /^[\s>]*/.exec(line.text)[0];
  // Further down in a quote, in front of its > is still in it.
  const within = lead.includes(">") && line.number > 1 && /^\s*>/.test(doc.line(line.number - 1).text);
  const pos = within ? Math.max(start, line.from + lead.length) : start;
  const next = `\n${lead.trimEnd()}`;
  for (let node = syntaxTree(state).resolveInner(pos, 1); node; node = node.parent) {
    // After a code block, and so after a diagram, rather than in it.
    if (node.name === "FencedCode" && node.from < pos) {
      const end = doc.lineAt(node.to);
      return { at: end.to, before: `${next}\n${lead}`, after: "" };
    }
  }
  const rest = line.text.slice(pos - line.from);
  const marker = /^[\s>]*\[![^\]\n]+\][+-]?[ \t]*/.exec(line.text);
  // On the `[!type]` of a callout: the first thing in it, below the title.
  if (marker && pos > line.from && pos - line.from < marker[0].length) return { at: line.to, before: `\n${lead}`, after: "" };
  const prefix = line.text.slice(0, pos - line.from);
  if (/^[\s>]*$/.test(prefix) && OPENS_BLOCK.test(rest.trimStart())) {
    const gap = `\n${prefix.trimEnd()}\n`;
    return prefix.trim() ? { at: pos, before: "", after: gap + prefix } : { at: line.from, before: "", after: gap };
  }
  return { at: pos, before: "", after: "" };
};

/** Fill in the address of a picture, or say it's gone. */
export const loadPicture = (img, name, imageUrl, onResize) => {
  const missing = () => {
    const note = document.createElement("span");
    note.className = "cm-np-missing";
    note.textContent = "Picture not found";
    img.replaceWith(note);
    onResize?.();
  };
  img.addEventListener("load", () => onResize?.());
  img.addEventListener("error", missing);
  Promise.resolve(imageUrl?.(name)).then((url) => (url ? (img.src = url) : missing()), missing);
};

export class PictureWidget extends WidgetType {
  /** `arrange` handles a press on the picture, and on the corner that resizes it. */
  constructor(name, width, selected, imageUrl, arrange) {
    super();
    this.name = name;
    this.width = width;
    this.selected = selected;
    this.imageUrl = imageUrl;
    this.arrange = arrange;
  }

  eq(other) {
    return other.name === this.name && other.width === this.width && other.selected === this.selected;
  }

  toDOM(view) {
    const wrap = document.createElement("span");
    wrap.className = "cm-np-picture";
    wrap.npPicture = { view, name: this.name };
    const img = document.createElement("img");
    img.alt = "Picture";
    img.draggable = false;
    const handle = document.createElement("span");
    handle.className = "cm-np-handle";
    wrap.append(img, handle);
    wrap.addEventListener("mousedown", (ev) => ev.preventDefault());
    handle.addEventListener("pointerdown", (ev) => this.arrange.startResize(ev, wrap));
    wrap.addEventListener("pointerdown", (ev) => ev.target !== handle && this.arrange.press(ev, wrap));
    this.show(wrap);
    loadPicture(img, this.name, this.imageUrl, () => view.requestMeasure());
    return wrap;
  }

  /** The same picture in another size stays the same element, so it can't flicker. */
  updateDOM(wrap, view) {
    if (wrap.npPicture?.name !== this.name || wrap.npPicture.view !== view) return false;
    this.show(wrap);
    return true;
  }

  show(wrap) {
    wrap.classList.toggle("cm-np-selected", this.selected);
    const img = wrap.querySelector("img");
    if (!img) return;
    if (this.width) img.setAttribute("width", this.width);
    else img.removeAttribute("width");
  }

  // Presses are the picture's own, but files can be dropped on it.
  ignoreEvent(ev) {
    return !/^dr(?:ag|op)/.test(ev.type);
  }
}

/** The box a file is shown as. The note element downloads it when it's clicked. */
export class FileWidget extends WidgetType {
  /** `drawFile(link, name, label)` makes a link into the box, size and all. */
  constructor(name, label, drawFile) {
    super();
    this.name = name;
    this.label = label;
    this.drawFile = drawFile;
  }

  eq(other) {
    return other.name === this.name && other.label === this.label;
  }

  toDOM() {
    const link = document.createElement("a");
    link.className = "cm-np-file";
    this.drawFile(link, this.name, this.label);
    return link;
  }

  ignoreEvent(ev) {
    return !/^dr(?:ag|op)/.test(ev.type);
  }
}

/** The cursor steps over a picture or a file, and Backspace takes it whole, as if one letter. */
export const solidPictures = EditorView.atomicRanges.of((view) => {
  const found = [];
  for (const match of view.state.doc.toString().matchAll(/!\[\[([^\]|\n]+)(?:\|[^\]\n]*)?\]\]/g)) {
    const name = match[1].trim();
    if ((isPicture(name) || isFile(name)) && !isCode(view.state, match.index)) found.push(Decoration.mark({}).range(match.index, match.index + match[0].length));
  }
  return RangeSet.of(found);
});

/** What is on its way in one go: how far it is, and a button to stop it. */
class Upload {
  constructor(files) {
    this.files = files;
    this.done = files.map(() => 0);
    this.stop = new AbortController();
    this.shown = new Set();
  }

  get text() {
    const [first] = this.files;
    const what = this.files.length > 1 ? `${this.files.length} files` : first.type.startsWith("image/") ? "picture" : fileLabel(first.name);
    const total = this.files.reduce((sum, file) => sum + file.size, 0);
    const done = this.done.reduce((sum, bytes) => sum + bytes, 0);
    // All of it sent is not all of it stored.
    return `Adding ${what}…${done && total ? ` ${Math.min(99, Math.floor((done / total) * 100))}%` : ""}`;
  }

  progress(index, bytes) {
    this.done[index] = bytes;
    for (const el of this.shown) el.textContent = this.text;
  }

  /** A line saying how far it is, which keeps itself up to date. */
  draw() {
    const el = document.createElement("span");
    el.className = "cm-np-uploading";
    const text = document.createElement("span");
    text.textContent = this.text;
    this.shown.add(text);
    const cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "cm-np-cancel";
    cancel.textContent = "Cancel";
    cancel.addEventListener("mousedown", (ev) => ev.preventDefault());
    cancel.addEventListener("click", (ev) => {
      ev.stopPropagation();
      this.stop.abort();
    });
    el.append(text, cancel);
    return el;
  }
}

class UploadWidget extends WidgetType {
  constructor(upload) {
    super();
    this.upload = upload;
  }

  eq(other) {
    return other.upload === this.upload;
  }

  toDOM() {
    return this.upload.draw();
  }

  ignoreEvent() {
    return true;
  }
}

const start = StateEffect.define({ map: (value, mapping) => ({ ...value, pos: mapping.mapPos(value.pos) }) });
const finish = StateEffect.define();

/** Where pictures on their way will go, kept in place as the text around changes. */
const waiting = StateField.define({
  create: () => Decoration.none,
  update(set, tr) {
    set = set.map(tr.changes);
    for (const effect of tr.effects) {
      if (effect.is(start)) {
        const { id, pos } = effect.value;
        set = set.update({ add: [Decoration.widget({ widget: new UploadWidget(id), side: 1, id }).range(pos)] });
      } else if (effect.is(finish)) {
        set = set.update({ filter: (_from, _to, value) => value.spec.id !== effect.value });
      }
    }
    return set;
  },
  provide: (field) => EditorView.decorations.from(field),
});

const accepted = (file) => PICTURES.split(",").includes(file.type) && file.size <= LARGEST_PICTURE;

/** The files in a paste or drop. A folder looks like one, but can't be read. */
export const filesIn = (transfer) => {
  const folders = [...(transfer?.items || [])].filter((item) => item.kind === "file").map((item) => !!item.webkitGetAsEntry?.()?.isDirectory);
  const files = [...(transfer?.files || [])];
  return folders.length === files.length ? files.filter((_file, i) => !folders[i]) : files;
};

/** Hands files pasted or dropped on an editor to `add(files, position)`. */
const receive = (add) =>
  EditorView.domEventHandlers({
    paste(ev, view) {
      const files = filesIn(ev.clipboardData);
      // Cells copied from a spreadsheet come with a picture of themselves.
      if (!files.length || ev.clipboardData.getData("text/plain").trim()) return false;
      ev.preventDefault();
      const range = view.state.selection.main;
      // A file takes longer and can be stopped, so what's selected stays before it.
      if (!range.empty && files.every(accepted)) view.dispatch({ changes: { from: range.from, to: range.to }, userEvent: "delete" });
      add(files, view.state.selection.main.to);
      return true;
    },
    dragover(ev) {
      if (ev.dataTransfer?.types.includes("Files")) ev.preventDefault();
      return false;
    },
    drop(ev, view) {
      if (!ev.dataTransfer?.files.length) return false;
      ev.preventDefault();
      add(filesIn(ev.dataTransfer), view.posAtCoords({ x: ev.clientX, y: ev.clientY }, false));
      return true;
    },
  });

/**
 * `upload(file)` stores a picture and resolves to its name, and
 * `attach(file, {signal, onProgress})` does so for any other file. `onError(message)`
 * says why one couldn't be. `getView()` is the note's editor.
 */
export const createPictures = ({ upload, attach, onError, getView }) => {
  const running = new Set();
  let closed = false;

  /**
   * Upload files and put them at a position, wherever that has moved to by then.
   * Pictures are shown, unless `asFiles` says to attach them like the rest.
   * Returns the upload, with `finished` for when it's all in the note, or null.
   */
  const add = (files, pos, inTable = false, asFiles = false) => {
    if (!files.length) {
      onError?.("Folders can't be added. Add the files in it, or a zip of it.");
      return null;
    }
    if (!upload || !attach) return null;
    const view = getView();
    const id = new Upload(files);
    view.dispatch({ effects: start.of({ id, pos: Math.min(pos, view.state.doc.length) }) });
    const store = async (file, i) => {
      if (accepted(file) && !asFiles) return [await upload(file, { signal: id.stop.signal })];
      const name = await attach(file, { signal: id.stop.signal, onProgress: (bytes) => id.progress(i, bytes) });
      return [name, fileLabel(file.name)];
    };
    const job = Promise.allSettled(files.map(store)).then((results) => {
      running.delete(id);
      if (closed) return;
      const failed = results.find((result) => result.status === "rejected" && result.reason?.name !== "AbortError");
      if (failed) onError?.(failed.reason?.message || "The file could not be added.");
      let at = null;
      view.state.field(waiting).between(0, view.state.doc.length, (from, _to, value) => {
        if (value.spec.id === id) at = from;
      });
      const stored = results.filter((r) => r.status === "fulfilled").map((r) => r.value);
      if (at === null && stored.length) onError?.("Not added: the place for it in the note was deleted.");
      if (at === null || !stored.length) {
        view.dispatch({ effects: finish.of(id) });
        return;
      }
      // A table's rows are one line each, and a bare | would end the cell.
      const inRow = inTable || isInTable(view.state, at);
      const bar = inRow ? "\\|" : "|";
      let insert = stored.map((parts) => `![[${parts.join(bar)}]]`).join(inRow ? " " : "\n");
      // On a line of its own the cursor goes on below, so the picture shows.
      if (!inTable && !view.state.doc.lineAt(at).text.trim()) insert += "\n";
      const { main } = view.state.selection;
      const here = main.empty && main.head === at;
      if (!inRow) {
        const clear = clearOf(view.state, at);
        at = clear.at;
        insert = clear.before + insert + clear.after;
      }
      view.dispatch({
        changes: { from: at, insert },
        effects: finish.of(id),
        selection: !inTable && here ? { anchor: at + insert.length } : undefined,
        annotations: inTable ? tableEdit.of(true) : [],
        userEvent: "input.paste",
      });
    });
    id.finished = job;
    running.add(id);
    return id;
  };

  return {
    add,
    extension: [waiting, dropCursor(), receive((files, pos) => add(files, pos))],
    cellExtension: (addToCell) => receive(addToCell),
    get busy() {
      return running.size > 0;
    },
    /** Resolves once everything on its way is in the note. */
    async settled() {
      while (running.size) await Promise.all([...running].map((id) => id.finished));
    },
    /** Stop what's still on its way: there's no note left to put it in. */
    close() {
      closed = true;
      for (const id of running) id.stop.abort();
    },
  };
};
