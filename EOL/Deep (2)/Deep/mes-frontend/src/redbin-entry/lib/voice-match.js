// Ported from the Red Bin portal (src/lib/voice-match.ts) by /home/server/mes_test_site/rbentry_1216/port.py on 16-12-2026.
// Do not edit by hand: change the portal file and re-run the port.
const NUM = {
  ek: 1,
  one: 1,
  do: 2,
  two: 2,
  teen: 3,
  three: 3,
  char: 4,
  chaar: 4,
  four: 4,
  paanch: 5,
  panch: 5,
  five: 5,
  chhe: 6,
  cheh: 6,
  six: 6,
  saat: 7,
  seven: 7,
  aath: 8,
  eight: 8,
  nau: 9,
  nine: 9,
  das: 10,
  ten: 10
};
const PHRASES = [
  ["an planned", "unplanned"],
  ["un planned", "unplanned"],
  ["not planned", "unplanned"],
  ["non planned", "unplanned"],
  ["no planned", "unplanned"],
  ["bina planned", "unplanned"],
  ["without planned", "unplanned"],
  ["planned nahi", "unplanned"],
  ["planned nahin", "unplanned"],
  ["planned nai", "unplanned"],
  ["and planned", "andplanned"],
  ["semiauto", "semi auto"],
  // How the recogniser has written "Semi Auto" on the line (16-Oct: "Semioto").
  ["semioto", "semi auto"],
  ["semi oto", "semi auto"],
  ["semi otto", "semi auto"],
  ["semi ato", "semi auto"],
  ["semi auto", "semi auto"]
];
const CANON = {
  inner: "inr",
  outer: "otr",
  right: "rh",
  left: "lh",
  assembly: "assy",
  plaand: "planned",
  plannd: "planned",
  plan: "planned",
  unplan: "unplanned",
  anplanned: "unplanned",
  pieces: "pcs",
  piece: "pcs",
  nos: "pcs",
  nag: "pcs",
  quantity: "qty"
};
const FILLER = /* @__PURE__ */ new Set(["please", "the", "is", "hai", "wala", "wali", "and", "aur", "number", "slash"]);
const SEP = `\u2013\u2014\\-_/#.,:;()+?!"\u201C\u201D\xBF\xA1\u2026`;
const rawWords = (s) => String(s).toLowerCase().replace(/['’]/g, "").replace(new RegExp(`[${SEP}]+`, "g"), " ").split(/\s+/).filter(Boolean);
const WORD_RE = new RegExp(`(?:[^${SEP}\\s'\u2019]|['\u2019])+`, "g");
const rawTokens = (r) => [...r.matchAll(WORD_RE)].map((m) => ({ w: m[0].toLowerCase().replace(/['’]/g, ""), s: m.index ?? 0, e: (m.index ?? 0) + m[0].length })).filter((t) => t.w);
const canon = (w) => /^0+\d/.test(w) ? String(Number(w)) : CANON[w] ?? w;
function entryWords(label) {
  return (" " + rawWords(label).map(canon).join(" ") + " ").split(" s auto ").join(" semi auto ").trim().split(" ").filter(Boolean);
}
const PHRASE_TOKENS = PHRASES.map(([a, b]) => [a.split(" "), b.split(" ")]);
function speech(text) {
  const raw = String(text).trim().split(/\s+/).filter(Boolean);
  let toks = raw.flatMap((r, i) => rawTokens(r).map(({ w, s, e }) => ({ w: NUM[w] != null ? String(NUM[w]) : canon(w), from: i, to: i, s, e })));
  for (const [a, b] of PHRASE_TOKENS) {
    const next = [];
    for (let i = 0; i < toks.length; ) {
      if (a.every((w, k) => toks[i + k]?.w === w)) {
        const first = toks[i], last = toks[i + a.length - 1];
        for (const w of b) next.push({ w, from: first.from, to: last.to, s: first.s, e: last.e });
        i += a.length;
      } else {
        next.push(toks[i]);
        i++;
      }
    }
    toks = next;
  }
  const out = [];
  let spelt = false;
  for (const t of toks) {
    if (!t.w || FILLER.has(t.w)) continue;
    const w = canon(t.w);
    const prev = out[out.length - 1];
    if (/^[a-z]$/.test(w) && spelt && prev && prev.w.length <= 3) out[out.length - 1] = { w: prev.w + w, from: prev.from, to: t.to, s: prev.s, e: t.e };
    else {
      out.push({ ...t, w });
      spelt = /^[a-z]$/.test(w);
    }
  }
  for (let i = 0; i < out.length - 1; i++) {
    if (out[i].w === "planned" && /^(nahi|nahin|nai)$/.test(out[i + 1].w)) out.splice(i, 2, { w: "unplanned", from: out[i].from, to: out[i + 1].to, s: out[i].s, e: out[i + 1].e });
  }
  return { words: out.map((t) => t.w), tokens: out, raw };
}
function spokenWords(text) {
  return speech(text).words;
}
const lev = (a, b) => {
  const d = Array.from({ length: a.length + 1 }, (_, i) => [i]);
  for (let j = 1; j <= b.length; j++) d[0][j] = j;
  for (let i = 1; i <= a.length; i++) for (let j = 1; j <= b.length; j++)
    d[i][j] = Math.min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
  return d[a.length][b.length];
};
const sim = (a, b) => !a || !b ? 0 : 1 - lev(a, b) / Math.max(a.length, b.length);
const same = (a, b) => a === b || a.length >= 6 && b.length >= 6 && !/\d/.test(a + b) && sim(a, b) >= 0.85;
function fits(piece, entry) {
  const free = [...entry];
  for (const x of piece) {
    const j = free.findIndex((y) => same(x, y));
    if (j < 0) return false;
    free.splice(j, 1);
  }
  return true;
}
function pick(options, piece) {
  if (!piece.length) return { kind: "none" };
  const ranked = options.map((opt) => {
    const ow = entryWords(opt.label);
    if (!fits(piece, ow)) return { opt, score: 0 };
    const covered = ow.filter((y) => piece.some((x) => same(x, y))).length / ow.length;
    return { opt, score: 0.7 + 0.3 * covered };
  }).filter((r) => r.score > 0).sort((a, b) => b.score - a.score);
  if (!ranked.length) return { kind: "none" };
  if (ranked.length > 1 && ranked[0].score - ranked[1].score < 0.08 - 1e-9) {
    return { kind: "tie", near: ranked.filter((r) => ranked[0].score - r.score < 0.08 - 1e-9).slice(0, 4).map((r) => r.opt) };
  }
  return { kind: "hit", opt: ranked[0].opt };
}
const looseWord = (h, e) => {
  if (h === e) return 1;
  if (/\d/.test(h + e)) return 0;
  if (h.length >= 3 && e.length >= 3 && (e.startsWith(h) || h.startsWith(e))) return 0.85;
  const s = sim(h, e);
  return s >= 0.6 ? s : 0;
};
function closest(options, piece) {
  const heard = piece.filter((w) => w.length > 1 || /\d/.test(w));
  if (!heard.length) return null;
  const heardNums = heard.filter((w) => /\d/.test(w));
  let best = null, bestScore = 0;
  for (const opt of options) {
    const ew = entryWords(opt.label);
    if (!ew.length) continue;
    if (heardNums.some((n) => !ew.includes(n))) continue;
    const avg = (xs) => xs.reduce((a, b) => a + b, 0) / xs.length;
    const byWords = 0.5 * avg(heard.map((h) => Math.max(0, ...ew.map((e) => looseWord(h, e))))) + 0.5 * avg(ew.map((e) => Math.max(0, ...heard.map((h) => looseWord(h, e)))));
    const score = Math.max(byWords, sim(heard.join(""), ew.join("")));
    if (score > bestScore + 1e-9) {
      best = opt;
      bestScore = score;
    }
  }
  return bestScore >= 0.35 ? best : null;
}
function parseByBoxName(words, boxes, pendingKey, source) {
  const aliases = boxes.flatMap((box) => box.aliases.map((a) => ({ box, words: spokenWords(a) }))).filter((a) => a.words.length).sort((a, b) => b.words.length - a.words.length);
  const boxAt = (i) => aliases.find((a) => a.words.every((w, k) => words[i + k] === w)) ?? null;
  const out = { hits: [], misses: [], textOnly: [], pending: null, ignored: [], named: [] };
  const ends = (at) => {
    const list = [];
    for (let i = at + 1; i < words.length; i++) if (boxAt(i)) list.push(i);
    list.push(words.length);
    return list;
  };
  const valueAt = (box, at) => {
    if (at >= words.length || box.textOnly) return { kind: "none" };
    for (const end of ends(at)) {
      const piece = words.slice(at, end);
      if (box.number) {
        const n = piece[0];
        if (/^\d{1,3}$/.test(n) && Number(n) > 0 && (piece.length === 1 || piece.length === 2 && piece[1] === "pcs")) return { kind: "hit", end, value: n, label: n };
        continue;
      }
      const p = pick(box.options ?? [], piece);
      if (p.kind === "hit") return { kind: "hit", end, value: p.opt.value, label: p.opt.label };
      if (p.kind === "tie") return { kind: "hit", end, value: p.near[0].value, label: p.near[0].label, guess: true };
    }
    if (!box.number && box.options?.length) {
      const end = ends(at)[0];
      const c = closest(box.options, words.slice(at, end));
      if (c) return { kind: "hit", end, value: c.value, label: c.label, guess: true };
    }
    return { kind: "none" };
  };
  const exactAt = (box, at) => {
    const v = valueAt(box, at);
    return v.kind === "hit" && !v.guess;
  };
  const asSaid = (at, end, sentence) => {
    const t = source?.tokens;
    const plain = words.slice(at, end).join(" ");
    if (!t || !source || end <= at || !t[at] || !t[end - 1]) return plain;
    let a = t[at].from, as = t[at].s, b = t[end - 1].to, be = t[end - 1].e;
    if (sentence) {
      if (at === 0) {
        a = 0;
        as = 0;
      } else if (t[at - 1]) {
        a = t[at - 1].to;
        as = t[at - 1].e;
      }
      if (end === words.length) {
        b = source.raw.length - 1;
        be = source.raw[b].length;
      }
    }
    const parts = source.raw.slice(a, b + 1);
    if (!parts.length) return plain;
    parts[parts.length - 1] = parts[parts.length - 1].slice(0, be);
    parts[0] = parts[0].slice(as);
    return parts.join(" ").replace(/^[\s,.;:!?"“”'‘’–—-]+|[\s,.;:!?"“”'‘’–—-]+$/g, "") || plain;
  };
  const take = (box, at) => {
    if (!out.named.includes(box.key)) out.named.push(box.key);
    if (box.free) {
      if (at >= words.length || box.free === "name" && boxAt(at)) {
        out.pending = box.key;
        return at;
      }
      const end2 = box.free === "sentence" ? words.length : ends(at)[0];
      const text = asSaid(at, end2, box.free === "sentence");
      if (!text) {
        out.pending = box.key;
        return end2;
      }
      out.hits.push({ key: box.key, value: text, label: text, heard: text });
      return end2;
    }
    if (box.textOnly) {
      if (!out.textOnly.includes(box.label)) out.textOnly.push(box.label);
      return boxAt(at) ? at : ends(at)[0];
    }
    if (at >= words.length) {
      out.pending = box.key;
      return at;
    }
    const v = valueAt(box, at);
    if (v.kind === "hit") {
      if (v.guess && boxAt(at)) {
        out.pending = box.key;
        return at;
      }
      out.hits.push({ key: box.key, value: v.value, label: v.label, heard: words.slice(at, v.end).join(" "), ...v.guess ? { guess: true } : {} });
      return v.end;
    }
    if (v.kind === "tie") {
      out.misses.push({ key: box.key, label: box.label, heard: words.slice(at, v.end).join(" "), near: v.near });
      return v.end;
    }
    if (boxAt(at)) {
      out.pending = box.key;
      return at;
    }
    const end = ends(at)[0];
    out.misses.push({ key: box.key, label: box.label, heard: words.slice(at, end).join(" "), near: [] });
    return end;
  };
  let pos = 0;
  const waiting = pendingKey ? boxes.find((b) => b.key === pendingKey && !b.textOnly) : void 0;
  if (waiting?.free === "sentence" && words.length && boxAt(0)) {
    const asBoxes = parseByBoxName(words, boxes, null, source);
    const boxOf = (k) => boxes.find((b) => b.key === k);
    const unknown = (k) => {
      const b = boxOf(k);
      return !!b && !b.number && !b.free && !b.textOnly && !b.options?.length;
    };
    if (boxAt(0).box.key === waiting.key) return asBoxes;
    if (asBoxes.pending && !asBoxes.hits.length && !asBoxes.misses.length) return asBoxes;
    const listValue = asBoxes.hits.some((h) => !boxOf(h.key)?.free && !h.guess) || asBoxes.misses.some((m) => unknown(m.key));
    const textTook = asBoxes.hits.some((h) => !!boxOf(h.key)?.free) || asBoxes.textOnly.length > 0;
    if (listValue && !textTook && asBoxes.misses.every((m) => unknown(m.key))) return asBoxes;
  }
  if (waiting && words.length && (!boxAt(0) || waiting.free === "sentence" || exactAt(waiting, 0))) pos = take(waiting, 0);
  while (pos < words.length) {
    const named = boxAt(pos);
    if (!named) {
      out.ignored.push(words[pos]);
      pos++;
      continue;
    }
    out.pending = null;
    pos = take(named.box, pos + named.words.length);
  }
  return out;
}
export {
  entryWords,
  parseByBoxName,
  speech,
  spokenWords
};
