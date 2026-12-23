/*
 * Pictures in the editor: pasting, dropping and picking them, and showing the ones
 * a note holds. A picture is written as `![[name.png]]`, the way Obsidian does.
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

/** The width in `![[name.png|300]]`, which can follow a caption: `|Fuse box|300`. */
export const pictureWidth = (label) => /(?:^|\|)(\d{1,4})(?:x\d+)?$/.exec(label || "")?.[1] || "";

/** Whether a place in the text is code, where a picture's text is only that. */
export const isCode = (state, pos) => {
  for (let node = syntaxTree(state).resolveInner(pos, 1); node; node = node.parent) {
    if (/Code(?!Mark)/.test(node.name)) return true;
  }
  return false;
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

/** The cursor steps over a picture, and Backspace takes it whole, as if one letter. */
export const solidPictures = EditorView.atomicRanges.of((view) => {
  const found = [];
  for (const match of view.state.doc.toString().matchAll(/!\[\[([^\]|\n]+)(?:\|[^\]\n]*)?\]\]/g)) {
    if (isPicture(match[1].trim()) && !isCode(view.state, match.index)) found.push(Decoration.mark({}).range(match.index, match.index + match[0].length));
  }
  return RangeSet.of(found);
});

class UploadWidget extends WidgetType {
  eq() {
    return true;
  }

  toDOM() {
    const el = document.createElement("span");
    el.className = "cm-np-uploading";
    el.textContent = "Adding picture…";
    return el;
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
        set = set.update({ add: [Decoration.widget({ widget: new UploadWidget(), side: 1, id }).range(pos)] });
      } else if (effect.is(finish)) {
        set = set.update({ filter: (_from, _to, value) => value.spec.id !== effect.value });
      }
    }
    return set;
  },
  provide: (field) => EditorView.decorations.from(field),
});

const accepted = (file) => PICTURES.split(",").includes(file.type);
const filesIn = (transfer) => [...(transfer?.files || [])];

/** Hands files pasted or dropped on an editor to `add(files, position)`. */
const receive = (add) =>
  EditorView.domEventHandlers({
    paste(ev, view) {
      const files = filesIn(ev.clipboardData).filter((file) => file.type.startsWith("image/"));
      // Cells copied from a spreadsheet come with a picture of themselves.
      if (!files.length || ev.clipboardData.getData("text/plain").trim()) return false;
      ev.preventDefault();
      const range = view.state.selection.main;
      if (!range.empty && files.some(accepted)) view.dispatch({ changes: { from: range.from, to: range.to }, userEvent: "delete" });
      add(files, view.state.selection.main.head);
      return true;
    },
    dragover(ev) {
      if (ev.dataTransfer?.types.includes("Files")) ev.preventDefault();
      return false;
    },
    drop(ev, view) {
      const files = filesIn(ev.dataTransfer);
      if (!files.length) return false;
      ev.preventDefault();
      add(files, view.posAtCoords({ x: ev.clientX, y: ev.clientY }, false));
      return true;
    },
  });

/**
 * `upload(file)` stores a picture and resolves to its name; `onError(message)` says
 * why one couldn't be. `getView()` is the note's editor.
 */
export const createPictures = ({ upload, onError, getView }) => {
  const running = new Set();
  let closed = false;

  /** Upload files and put them at a position, wherever that has moved to by then. */
  const add = (files, pos, inTable = false) => {
    const pictures = files.filter(accepted);
    if (pictures.length < files.length) onError?.("Only PNG, JPEG, GIF, WebP and AVIF pictures can be added.");
    if (!pictures.length || !upload) return null;
    const view = getView();
    const id = {};
    view.dispatch({ effects: start.of({ id, pos: Math.min(pos, view.state.doc.length) }) });
    const job = Promise.allSettled(pictures.map((file) => upload(file))).then((results) => {
      running.delete(job);
      if (closed) return;
      const failed = results.find((result) => result.status === "rejected");
      if (failed) onError?.(failed.reason?.message || "The picture could not be added.");
      let at = null;
      view.state.field(waiting).between(0, view.state.doc.length, (from, _to, value) => {
        if (value.spec.id === id) at = from;
      });
      const names = results.filter((r) => r.status === "fulfilled").map((r) => `![[${r.value}]]`);
      if (at === null || !names.length) {
        view.dispatch({ effects: finish.of(id) });
        return;
      }
      let insert = names.join(inTable ? " " : "\n");
      // On a line of its own the cursor goes on below, so the picture shows.
      if (!inTable && !view.state.doc.lineAt(at).text.trim()) insert += "\n";
      const { main } = view.state.selection;
      view.dispatch({
        changes: { from: at, insert },
        effects: finish.of(id),
        selection: !inTable && main.empty && main.head === at ? { anchor: at + insert.length } : undefined,
        annotations: inTable ? tableEdit.of(true) : [],
        userEvent: "input.paste",
      });
    });
    running.add(job);
    return job;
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
      while (running.size) await Promise.all(running);
    },
    close: () => (closed = true),
  };
};
