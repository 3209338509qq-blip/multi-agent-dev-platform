export function escapeSearch(query: string) {
  return query.replace(/[.*+?^$()|[\]{}\\]/g, "\\$&");
}

// Case-insensitive regular expressions preserve UTF-16 positions in the original
// text. Searching a lowercased copy can shift each offset after a case expansion.
export function literalOffsets(text: string, query: string, matchCase = false) {
  if (!query) return [];
  const pattern = new RegExp(escapeSearch(query), matchCase ? "gu" : "giu");
  const found: number[] = [];
  let match;
  while ((match = pattern.exec(text))) found.push(match.index);
  return found;
}
