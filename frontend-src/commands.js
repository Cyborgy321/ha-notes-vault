/*
 * The toolbar's formatting commands. Each is an ordinary CodeMirror command and
 * one undo step. What is already marked is read off the syntax tree, not guessed
 * from the characters, so `*` for italic and `**` for bold can't be confused.
 */

import { startCompletion } from "@codemirror/autocomplete";
import { isolateHistory } from "@codemirror/commands";
import { ensureSyntaxTree, syntaxTree } from "@codemirror/language";
import { EditorSelection } from "@codemirror/state";
import { calloutAt } from "./blocks.js";

const tree = (state) => ensureSyntaxTree(state, state.doc.length, 200) || syntaxTree(state);

/** Code blocks, tables and underlined headings, by the lines they cover. */
const blocks = (state) => {
  const found = [];
  tree(state).iterate({
    enter(node) {
      if (!/^(FencedCode|CodeBlock|Table|SetextHeading\d)$/.test(node.name)) return;
      found.push({
        name: node.name,
        from: state.doc.lineAt(node.from).from,
        to: state.doc.lineAt(node.to).to,
      });
    },
  });
  return found;
};

const blockAt = (all, pos, pattern) =>
  all.find((b) => pattern.test(b.name) && pos >= b.from && pos <= b.to);
const CODE = /^(FencedCode|CodeBlock)$/;
const RULE = /^\s*(?:>\s?)*\s*([-*_])(?:\s*\1){2,}\s*$/;

/** One transaction, kept apart from the typing around it in the undo history. */
const apply = (view, spec) =>
  view.dispatch({
    ...spec,
    annotations: isolateHistory.of("full"),
    userEvent: "input.format",
    scrollIntoView: true,
  });

// ---------------------------------------------------------------- inline marks

const INLINE = {
  bold: { node: "StrongEmphasis", mark: "**" },
  italic: { node: "Emphasis", mark: "*" },
  strike: { node: "Strikethrough", mark: "~~" },
  code: { node: "InlineCode", mark: "`" },
};

/** The inline constructs on a line, with the ranges of their opening and closing marks. */
const inlineNodes = (state, line) => {
  const nodes = [];
  tree(state).iterate({
    from: line.from,
    to: line.to,
    enter(node) {
      const { name, from, to } = node;
      if (/^(StrongEmphasis|Emphasis|Strikethrough|InlineCode)$/.test(name)) {
        const marks = [];
        for (let c = node.node.firstChild; c; c = c.nextSibling) {
          if (/^(EmphasisMark|StrikethroughMark|CodeMark)$/.test(c.name)) marks.push([c.from, c.to]);
        }
        if (marks.length >= 2) {
          nodes.push({ name, from, to, open: marks[0], close: marks[marks.length - 1] });
        }
      } else if (name === "Link" || name === "Image" || name === "Autolink") {
        nodes.push({ name, from, to });
      } else if (name === "URL" && !/^(Link|Image|Autolink)$/.test(node.node.parent?.name)) {
        nodes.push({ name, from, to });
      }
    },
  });
  for (const match of line.text.matchAll(/!?\[\[[^\]\n]+\]\]/g)) {
    const from = line.from + match.index;
    nodes.push({ name: "Wikilink", from, to: from + match[0].length });
  }
  return nodes;
};

/** Grow a segment until wrapping it can't cut another construct in half. */
const expand = (state, nodes, seg, kind) => {
  let { from, to } = seg;
  for (let changed = true; changed; ) {
    changed = false;
    for (const n of nodes) {
      if (from <= n.from && to >= n.to) continue;
      const overlaps = from < n.to && to > n.from;
      const inside = from >= n.from && to <= n.to;
      // Adjacent marks of the same kind would run together: merge them instead.
      let grow = n.name === INLINE[kind].node && (n.to === from || n.from === to);
      if (overlaps && !inside) grow = true;
      else if (overlaps && inside) {
        if (n.open) {
          // Starting or ending among the marks means the whole construct.
          grow ||= from < n.open[1] || to > n.close[0];
          grow ||= n.name === "InlineCode" && kind !== "code";
        } else if (n.name === "Link") {
          // Marks inside a link's label are fine; anywhere else they break it.
          const end = state.sliceDoc(n.from, n.to).indexOf("](");
          grow ||= end < 0 || from <= n.from || to > n.from + end;
        } else {
          grow = true;
        }
      }
      if (grow && (n.from < from || n.to > to)) {
        from = Math.min(from, n.from);
        to = Math.max(to, n.to);
        changed = true;
      }
    }
  }
  return { from, to };
};

/** The construct of this kind that already marks all of a segment, if any. */
const covering = (nodes, seg, kind) => {
  let { from, to } = seg;
  for (;;) {
    const found = nodes.find((n) => n.name === INLINE[kind].node && n.from <= from && n.to >= to);
    if (found) return found;
    // Look through other marks wrapping exactly the selection, as in ***both***.
    const shell = nodes.find((n) => n.open && n.from === from && n.to === to);
    if (!shell) return null;
    from = shell.open[1];
    to = shell.close[0];
  }
};

/** The text of a range, split line by line, without block markers or table pipes. */
const segments = (state, all, range) => {
  const out = [];
  const { doc } = state;
  for (let n = doc.lineAt(range.from).number; n <= doc.lineAt(range.to).number; n++) {
    const line = doc.line(n);
    if (blockAt(all, line.from, CODE) || RULE.test(line.text)) continue;
    const prefix = /^\s*(?:>\s*)*(?:(?:#{1,6}|(?:[-+*]|\d+[.)])(?:\s+\[[ xX]\])?)\s+)?/.exec(line.text)[0];
    const from = Math.max(range.from, line.from + prefix.length);
    const to = Math.min(range.to, line.to);
    let parts = [[from, to]];
    if (blockAt(all, line.from, /^Table$/)) {
      if (/^[\s|:-]+$/.test(line.text)) continue;
      let start = from;
      parts = [];
      for (const pipe of line.text.matchAll(/(?<!\\)\|/g)) {
        const at = line.from + pipe.index;
        if (at < from || at >= to) continue;
        parts.push([start, at]);
        start = at + 1;
      }
      parts.push([start, to]);
    }
    for (let [a, b] of parts) {
      while (a < b && /\s/.test(doc.sliceString(a, a + 1))) a++;
      while (b > a && /\s/.test(doc.sliceString(b - 1, b))) b--;
      if (a < b) out.push({ from: a, to: b, line });
    }
  }
  return out;
};

/** How many of `char` sit just before (step -1) or after (step 1) a position. */
const run = (state, pos, step, char) => {
  let n = 0;
  while (state.sliceDoc(pos + (step < 0 ? -n - 1 : n), pos + (step < 0 ? -n : n + 1)) === char) n++;
  return n;
};

const toggleInline = (kind) => (view) => {
  const { state } = view;
  const { mark } = INLINE[kind];
  const all = blocks(state);
  const changes = new Map();
  const add = (from, to, insert = "") => changes.set(`${from}:${to}:${insert}`, { from, to, insert });
  const unmark = (n) => {
    add(...n.open);
    add(...n.close);
  };
  const cursors = new Map();
  /** The cursors that got a word to type over between the marks. */
  const words = new Set();
  const found = [];

  state.selection.ranges.forEach((range, i) => {
    if (!range.empty) {
      for (const seg of segments(state, all, range)) {
        const nodes = inlineNodes(state, seg.line);
        const grown = { ...expand(state, nodes, seg, kind), line: seg.line };
        const last = found[found.length - 1];
        if (last && grown.from <= last.to) last.to = Math.max(last.to, grown.to);
        else found.push({ ...grown, nodes });
      }
      return;
    }
    const pos = range.head;
    if (blockAt(all, pos, CODE)) return;
    const inside = inlineNodes(state, state.doc.lineAt(pos)).find(
      (n) => n.name === INLINE[kind].node && n.from < pos && n.to > pos,
    );
    if (inside) return unmark(inside);
    const before = run(state, pos, -1, mark[0]);
    const after = run(state, pos, 1, mark[0]);
    // An empty pair is taken back. One `*` each side is italic; two are bold.
    const paired =
      kind === "italic"
        ? before % 2 === 1 && after % 2 === 1
        : before >= mark.length && after >= mark.length;
    const line = state.doc.lineAt(pos);
    const lead = state.sliceDoc(line.from, pos);
    if (paired) add(pos - mark.length, pos + mark.length);
    else if (kind === "strike" && PREFIX.exec(lead)[0] === lead) {
      // An empty pair where a line's text starts is a code fence, down to the end.
      add(pos, pos, `${mark}text${mark}`);
      cursors.set(i, pos);
      words.add(i);
    } else {
      add(pos, pos, mark + mark);
      cursors.set(i, pos);
    }
  });

  const covers = found.map((seg) => covering(seg.nodes, seg, kind));
  if (covers.every(Boolean)) covers.forEach(unmark);
  else {
    found.forEach((seg, i) => {
      if (covers[i]) return;
      let text = state.sliceDoc(seg.from, seg.to);
      const inner = seg.nodes.filter(
        (n) => n.name === INLINE[kind].node && n.from >= seg.from && n.to <= seg.to,
      );
      for (const [a, b] of inner.flatMap((n) => [n.open, n.close]).sort((x, y) => y[0] - x[0])) {
        text = text.slice(0, a - seg.from) + text.slice(b - seg.from);
      }
      inner.forEach(unmark);
      let open = mark;
      let close = mark;
      if (kind === "code") {
        // The fence must be longer than any run of backticks in the code.
        const longest = Math.max(0, ...(text.match(/`+/g) || []).map((t) => t.length));
        const ticks = "`".repeat(longest + 1);
        const pad = /^`|`$/.test(text) ? " " : "";
        open = ticks + pad;
        close = pad + ticks;
      }
      add(seg.from, seg.from, open);
      add(seg.to, seg.to, close);
    });
  }
  if (!changes.size) return true;

  const set = state.changes([...changes.values()]);
  const ranges = state.selection.ranges.map((range, i) => {
    if (cursors.has(i)) {
      const at = set.mapPos(cursors.get(i), -1) + mark.length;
      return words.has(i) ? EditorSelection.range(at, at + 4) : EditorSelection.cursor(at);
    }
    if (range.empty) return EditorSelection.cursor(set.mapPos(range.head));
    const from = set.mapPos(range.from, 1);
    return EditorSelection.range(from, Math.max(from, set.mapPos(range.to, -1)));
  });
  apply(view, { changes: set, selection: EditorSelection.create(ranges, state.selection.mainIndex) });
  return true;
};

export const toggleBold = toggleInline("bold");
export const toggleItalic = toggleInline("italic");
export const toggleStrike = toggleInline("strike");
export const toggleCode = toggleInline("code");

// -------------------------------------------------------------- line prefixes

// The spaces after a quote's `>` belong to it, or a nested list in there is missed.
const PREFIX = /^(\s*)((?:>\s*)*)((?:#{1,6}|[-+*]\s+\[[ xX]\]|[-+*]|\d+[.)])(?:\s+|$))?/;

const parseLine = (line) => {
  const [whole, indent, quote, marker = ""] = PREFIX.exec(line.text);
  const type = !marker
    ? ""
    : marker[0] === "#"
      ? "heading"
      : marker.includes("[")
        ? "task"
        : /^\d/.test(marker)
          ? "ordered"
          : "bullet";
  return { line, indent, quote, marker, type, rest: line.text.slice(whole.length) };
};

/** The line numbers the selection touches. */
const selectedLines = (state) => {
  const numbers = new Set();
  for (const range of state.selection.ranges) {
    const first = state.doc.lineAt(range.from).number;
    let last = state.doc.lineAt(range.to).number;
    // A selection ending at the start of a line doesn't take that line with it.
    if (last > first && range.to === state.doc.line(last).from) last--;
    for (let n = first; n <= last; n++) numbers.add(n);
  }
  return [...numbers].sort((a, b) => a - b);
};

/** The lines a heading or list command acts on: not code, tables or rules. */
const prefixLines = (state, all) => {
  const lines = selectedLines(state)
    .map((n) => state.doc.line(n))
    .filter((line) => {
      if (blockAt(all, line.from, /^(FencedCode|CodeBlock|Table)$/) || RULE.test(line.text)) return false;
      const setext = blockAt(all, line.from, /^Setext/);
      return !(setext && line.to === setext.to);
    });
  const filled = lines.filter((line) => parseLine(line).rest.trim() || parseLine(line).marker);
  return (filled.length ? filled : lines).map(parseLine);
};

/** Apply prefix changes; a cursor inside an old prefix lands after the new one. */
const applyPrefixes = (view, specs, zones) => {
  if (!specs.length) return true;
  const { state } = view;
  const set = state.changes(specs);
  const ranges = state.selection.ranges.map((range) => {
    if (range.empty) {
      const zone = zones.find((z) => range.head >= z.from && range.head <= z.to);
      return EditorSelection.cursor(set.mapPos(zone ? zone.to : range.head, 1));
    }
    const from = set.mapPos(range.from, -1);
    const to = set.mapPos(range.to, 1);
    return range.anchor <= range.head
      ? EditorSelection.range(from, to)
      : EditorSelection.range(to, from);
  });
  apply(view, { changes: set, selection: EditorSelection.create(ranges, state.selection.mainIndex) });
  return true;
};

const headingLevel = (all, info) => {
  const setext = blockAt(all, info.line.from, /^Setext/);
  if (setext) return Number(setext.name.slice(-1));
  return info.type === "heading" ? info.marker.trim().length : 0;
};

/** Sets every selected line to `type`, or to plain text if they all are already. */
const setPrefix = (view, type, level = 0) => {
  const { state } = view;
  const all = blocks(state);
  const lines = prefixLines(state, all);
  const off = type !== "heading" && lines.every((info) => info.type === type);
  const specs = [];
  const zones = [];
  const chosen = new Set(lines.map((info) => info.line.number));
  // Numbering carries on from a numbered item just above.
  const counts = new Map();
  const first = lines[0]?.line.number;
  if (first > 1) {
    const above = parseLine(state.doc.line(first - 1));
    if (above.type === "ordered") counts.set(above.indent.length, parseInt(above.marker, 10));
  }
  for (const info of lines) {
    const { line, indent, quote, marker } = info;
    let next = "";
    if (!off) {
      if (type === "heading") next = level ? `${"#".repeat(level)} ` : "";
      else if (type === "bullet") next = "- ";
      else if (type === "task") next = info.type === "task" ? `${marker.trimEnd()} ` : "- [ ] ";
      else {
        for (const depth of counts.keys()) if (depth > indent.length) counts.delete(depth);
        const count = (counts.get(indent.length) || 0) + 1;
        counts.set(indent.length, count);
        next = `${count}. `;
      }
    }
    // An indented heading could turn into a code block.
    const keep = type === "heading" && next ? "" : indent;
    const to = line.from + indent.length + quote.length + marker.length;
    zones.push({ from: line.from, to });
    if (off && info.rest.trim()) {
      // Text right below an item is part of it, so it takes a blank line between.
      const near = (n) => n >= 1 && n <= state.doc.lines && !chosen.has(n) && parseLine(state.doc.line(n)).type;
      const gap = quote.trimEnd();
      const above = near(line.number - 1);
      if (above && above !== "heading") {
        specs.push({ from: line.from, to, insert: `${gap}\n${keep}${quote}` });
        if (near(line.number + 1) === "ordered") specs.push({ from: line.to, insert: `\n${gap}` });
        continue;
      }
      if (near(line.number + 1) === "ordered") specs.push({ from: line.to, insert: `\n${gap}` });
    }
    if (keep + quote + next !== line.text.slice(0, to - line.from)) {
      specs.push({ from: line.from, to, insert: keep + quote + next });
    }
    // An underlined heading loses its underline, or it would stay a heading.
    const setext = blockAt(all, line.from, /^Setext/);
    if (setext) {
      const under = state.doc.lineAt(setext.to);
      if (!specs.some((s) => s.from === under.from - 1)) {
        specs.push({ from: under.from - 1, to: under.to });
      }
    }
  }
  return applyPrefixes(view, specs, zones);
};

/** Plain text, H1, H2, H3, and round again. */
export const cycleHeading = (view) => {
  const all = blocks(view.state);
  const [first] = prefixLines(view.state, all);
  if (!first) return true;
  const level = headingLevel(all, first);
  return setPrefix(view, "heading", level >= 3 ? 0 : level + 1);
};
export const toggleBullet = (view) => setPrefix(view, "bullet");
export const toggleOrdered = (view) => setPrefix(view, "ordered");
export const toggleTask = (view) => setPrefix(view, "task");

/** Selected lines, widened so a code block or table is never cut in two. */
const wholeBlocks = (state, all) => {
  const numbers = new Set(selectedLines(state));
  for (const n of [...numbers]) {
    const block = blockAt(all, state.doc.line(n).from, /^(FencedCode|CodeBlock|Table)$/);
    if (!block) continue;
    const last = state.doc.lineAt(block.to).number;
    for (let i = state.doc.lineAt(block.from).number; i <= last; i++) numbers.add(i);
  }
  return [...numbers].sort((a, b) => a - b).map((n) => state.doc.line(n));
};

export const toggleQuote = (view) => {
  const { state } = view;
  const lines = wholeBlocks(state, blocks(state));
  const off = lines.every((line) => /^\s*>/.test(line.text));
  const specs = [];
  const zones = [];
  for (const line of lines) {
    if (off) {
      const [whole, indent] = /^(\s*)>\s?/.exec(line.text);
      // Text right below a quote is part of it, > or not.
      const above = line === lines[0] && line.number > 1 && /^\s*>[\s>]*[^\s>]/.test(state.doc.line(line.number - 1).text);
      const gap = above && line.text.slice(whole.length).trim() ? "\n" : "";
      specs.push({ from: line.from, to: line.from + whole.length, insert: gap + indent });
      zones.push({ from: line.from, to: line.from + whole.length });
    } else if (!/^\s*>/.test(line.text)) {
      specs.push({ from: line.from, insert: "> " });
      zones.push({ from: line.from, to: line.from });
    }
  }
  return applyPrefixes(view, specs, zones);
};

/** The callout a position is in, the innermost one, with the quote that it is. */
const calloutAround = (state, pos) => {
  const line = state.doc.lineAt(pos);
  for (let node = tree(state).resolveInner(line.to, -1); node; node = node.parent) {
    const callout = node.name === "Blockquote" && calloutAt(state, node);
    if (callout) return { ...callout, quote: node };
  }
  return null;
};

// -------------------------------------------------------------- block inserts

const blank = (state, n) =>
  n < 1 || n > state.doc.lines || /^\s*(?:>\s*)?$/.test(state.doc.line(n).text);

/** Replace whole lines with a block, with a blank line either side of it. */
const placeBlock = (state, first, last, text) => {
  const before = blank(state, first.number - 1) ? "" : "\n";
  const after = blank(state, last.number + 1) ? "" : "\n";
  return {
    change: { from: first.from, to: last.to, insert: before + text + after },
    start: first.from + before.length,
  };
};

/** Where a new block goes: on an empty line, else after the line or block in use. */
const insertionPoint = (state) => {
  const { head } = state.selection.main;
  const all = blocks(state);
  let quote = null;
  for (let node = tree(state).resolveInner(state.doc.lineAt(head).to, -1); node; node = node.parent) {
    if (node.name === "Blockquote") quote = node;
  }
  // After a quote or a callout, which a block in the middle would split.
  if (quote) return { line: state.doc.lineAt(quote.to), empty: false };
  const block = blockAt(all, head, /^(FencedCode|CodeBlock|Table|SetextHeading\d)$/);
  const line = state.doc.lineAt(block ? block.to : head);
  return { line, empty: !block && !line.text.trim() };
};

const insertBlock = (view, text, select) => {
  const { state } = view;
  const { line, empty } = insertionPoint(state);
  let change;
  let start;
  if (empty) {
    ({ change, start } = placeBlock(state, line, line, text));
  } else {
    const after = blank(state, line.number + 1) ? "" : "\n";
    change = { from: line.to, insert: `\n\n${text}${after}` };
    start = line.to + 2;
  }
  // A divider leaves the cursor on the line below, which may need making.
  if (select === "after" && (change.to ?? change.from) === state.doc.length) change.insert += "\n";
  apply(view, {
    changes: change,
    selection:
      select === "after"
        ? { anchor: start + text.length + 1 }
        : { anchor: start + select[0], head: start + select[1] },
  });
  return true;
};

export const insertTable = (view) =>
  insertBlock(view, "| Column 1 | Column 2 |\n| --- | --- |\n|  |  |", [2, 10]);

const DIAGRAM = "```mermaid\nflowchart LR\n  A[Start] --> B[Finish]\n```";

/** A small diagram to go on from, with its first box's text selected. */
export const insertDiagram = (view) => {
  const at = DIAGRAM.indexOf("Start");
  return insertBlock(view, DIAGRAM, [at, at + 5]);
};

/** Put the lines in a callout, or take away the one the cursor is in. */
export const toggleCallout = (view) => {
  const { state } = view;
  const { doc } = state;
  const range = state.selection.main;
  const inside = calloutAround(state, range.head);
  if (inside) {
    const { quote, from, to, title, line } = inside;
    // How many quotes this one is in, each with a mark of its own on every line.
    const depth = doc.sliceString(line.from, quote.from).split(">").length - 1;
    const mark = new RegExp(`^((?:\\s*>){${depth}}\\s*)>[ \\t]?`);
    const changes = [];
    const last = doc.lineAt(quote.to).number;
    for (let n = line.number; n <= last; n++) {
      const current = doc.line(n);
      if (n === line.number) {
        // A line that only said what kind it was goes altogether.
        const bare = /^[\s>]*$/.test(doc.sliceString(current.from, quote.from));
        if (title || last === n || !bare) changes.push({ from: quote.from, to: title ? to : current.to });
        else changes.push({ from: current.from, to: current.to + 1 });
        continue;
      }
      const match = mark.exec(current.text);
      if (match) changes.push({ from: current.from + match[1].length, to: current.from + match[0].length });
    }
    apply(view, { changes });
    return true;
  }
  const lines = wholeBlocks(state, blocks(state));
  const first = lines[0];
  const last = lines[lines.length - 1];
  const body = doc.sliceString(first.from, last.to).split("\n");
  // A plain quote becomes the callout, rather than one inside it.
  const quoted = body.every((text) => /^\s*>/.test(text));
  const text = ["> [!note]", ...body.map((l) => (quoted ? l : `> ${l}`))].join("\n");
  const { change, start } = placeBlock(state, first, last, text);
  apply(view, { changes: change, selection: { anchor: start + text.length } });
  return true;
};

export const insertDivider = (view) => insertBlock(view, "---", "after");

export const toggleCodeBlock = (view) => {
  const { state } = view;
  const { doc } = state;
  const all = blocks(state);
  const range = state.selection.main;
  const inside = blockAt(all, range.from, /^FencedCode$/);
  if (inside) {
    const open = doc.lineAt(inside.from);
    const close = doc.lineAt(inside.to);
    const changes = [{ from: open.from, to: Math.min(open.to + 1, doc.length) }];
    if (close.number > open.number && /^[\s>]*(```|~~~)/.test(close.text)) {
      changes.push({ from: Math.max(close.from - 1, changes[0].to), to: close.to });
    }
    apply(view, { changes });
    return true;
  }
  const lines = wholeBlocks(state, all);
  const first = lines[0];
  const last = lines[lines.length - 1];
  const body = doc.sliceString(first.from, last.to);
  const quote = /^\s*(?:>\s?)*/.exec(first.text)[0];
  const prefix = quote.includes(">") ? quote : "";
  const longest = Math.max(2, ...(body.match(/`+/g) || []).map((t) => t.length));
  const fence = "`".repeat(longest + 1);
  const content = prefix && !body.startsWith(prefix) ? prefix + body : body;
  const { change, start } = placeBlock(
    state,
    first,
    last,
    `${prefix}${fence}\n${content}\n${prefix}${fence}`,
  );
  const offset = start + prefix.length + fence.length + 1;
  apply(view, {
    changes: change,
    selection: range.empty
      ? { anchor: offset + (range.head - first.from) }
      : { anchor: offset, head: offset + content.length },
  });
  return true;
};

// ----------------------------------------------------------------------- links

const linkAt = (state, pos) =>
  inlineNodes(state, state.doc.lineAt(pos)).find(
    (n) =>
      n.name === "Link" &&
      n.from <= pos &&
      n.to >= pos &&
      /^\[[^\]]*\]\(/.test(state.sliceDoc(n.from, n.to)),
  );

export const insertLink = (view) => {
  const { state } = view;
  const all = blocks(state);
  const range = state.selection.main;
  if (blockAt(all, range.from, CODE)) return true;
  // On a link already: take the link off and keep its label.
  const link = linkAt(state, range.from);
  if (link && range.to <= link.to) {
    const label = /^\[([^\]]*)\]/.exec(state.sliceDoc(link.from, link.to))[1];
    apply(view, {
      changes: { from: link.from, to: link.to, insert: label },
      selection: { anchor: link.from, head: link.from + label.length },
    });
    return true;
  }
  const seg = range.empty ? null : segments(state, all, range)[0];
  const from = seg ? seg.from : range.from;
  const to = seg ? seg.to : range.from;
  const text = state.sliceDoc(from, to);
  const url = /^(https?:\/\/|mailto:)\S+$/.test(text);
  const insert = url ? `[](${text})` : `[${text}]()`;
  apply(view, {
    changes: { from, to, insert },
    // The cursor goes to whichever half is still empty.
    selection: { anchor: from + (url || !text ? 1 : text.length + 3) },
  });
  return true;
};

export const insertNoteLink = (view) => {
  const { state } = view;
  const all = blocks(state);
  const range = state.selection.main;
  if (blockAt(all, range.from, CODE)) return true;
  const seg = range.empty ? null : segments(state, all, range)[0];
  const from = seg ? seg.from : range.from;
  const to = seg ? seg.to : range.from;
  const text = state.sliceDoc(from, to).replace(/[[\]|#]/g, "");
  apply(view, {
    changes: { from, to, insert: `[[${text}]]` },
    selection: { anchor: from + 2 + text.length },
  });
  view.focus();
  startCompletion(view);
  return true;
};

// ---------------------------------------------------------------- button state

/** Which toolbar buttons are "on" where the cursor is, and the heading level. */
export const activeFormats = (state) => {
  const range = state.selection.main;
  const line = state.doc.lineAt(range.head);
  const info = parseLine(line);
  const nodes = inlineNodes(state, line);
  const on = {};
  for (const [kind, { node }] of Object.entries(INLINE)) {
    on[kind] = nodes.some(
      (n) =>
        n.name === node &&
        (range.empty ? n.from < range.head && n.to > range.head : n.from <= range.from && n.to >= range.to),
    );
  }
  on.bullet = info.type === "bullet";
  on.ordered = info.type === "ordered";
  on.task = info.type === "task";
  on.callout = !!calloutAround(state, range.head);
  on.quote = info.quote !== "" && !on.callout;
  on.heading = info.type === "heading" ? info.marker.trim().length : 0;
  return on;
};
