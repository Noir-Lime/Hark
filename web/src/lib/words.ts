// Which words of a text a correction changed: for the history, where what Hark typed and what the
// user says was really said stand one above the other, and the difference should meet the eye.

export type Piece = { text: string; changed: boolean };
export type Compared = { was: Piece[]; now: Piece[] };

const MOST = 400; // words: a longer text is shown plain (the table below grows with the product of the two)

/** The words, the marks that close them and the white space between, in turn: joined again they are
 *  the text, to the character. (A mark at the end of a word is a part of its own, so that "notes,"
 *  and "notes" are the same word, and a comma that moved is not a changed word.) */
function parts(text: string): string[] {
  return text.split(/(\s+|[.,;:!?…]+(?=\s|$))/).filter((part) => part !== "");
}

const space = (part: string): boolean => /^\s/.test(part);
const mark = (part: string): boolean => /^[.,;:!?…]+$/.test(part);

/** Marks the parts that are not `kept`; white space between two changed words goes with them, so
 *  that a changed phrase is marked in one piece. Neighbours of a kind are joined. */
function pieces(all: string[], kept: Set<number>): Piece[] {
  const changed = all.map((part, at) => !space(part) && !kept.has(at));
  all.forEach((part, at) => {
    if (space(part)) changed[at] = at > 0 && at < all.length - 1 && changed[at - 1] && !kept.has(at + 1) && !space(all[at + 1]);
  });
  const joined: Piece[] = [];
  all.forEach((text, at) => {
    const last = joined[joined.length - 1];
    if (last && last.changed === changed[at]) last.text += text;
    else joined.push({ text, changed: changed[at] });
  });
  return joined;
}

/** The two texts in pieces, each marked as changed or not — or null when marking would say nothing:
 *  the texts are the same, have next to nothing in common, or are too long. */
export function compare(was: string, now: string): Compared | null {
  const [one, other] = [parts(was), parts(now)];
  const words = (all: string[]): number[] => all.flatMap((part, at) => (space(part) ? [] : [at]));
  const [a, b] = [words(one), words(other)];
  if (was === now || !a.length || !b.length || a.length > MOST || b.length > MOST) return null;

  // The longest run of words that both have, in their order: its length for every pair of beginnings…
  const wide = b.length + 1;
  const table = new Uint16Array((a.length + 1) * wide);
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      table[i * wide + j] = one[a[i]] === other[b[j]] ? table[(i + 1) * wide + j + 1] + 1 : Math.max(table[(i + 1) * wide + j], table[i * wide + j + 1]);
    }
  }
  // …and then the words themselves.
  const [keptOne, keptOther] = [new Set<number>(), new Set<number>()];
  for (let i = 0, j = 0; i < a.length && j < b.length; ) {
    if (one[a[i]] === other[b[j]]) {
      keptOne.add(a[i]);
      keptOther.add(b[j]);
      i += 1;
      j += 1;
    } else if (table[(i + 1) * wide + j] >= table[i * wide + j + 1]) i += 1;
    else j += 1;
  }
  // Another sentence altogether has nothing to point at. (Its full stop is no common ground: only words count.)
  const said = (all: string[], which: Iterable<number>): number => [...which].filter((at) => !mark(all[at])).length;
  if (said(one, keptOne) * 3 < Math.max(said(one, a), said(other, b))) return null;
  return { was: pieces(one, keptOne), now: pieces(other, keptOther) };
}
