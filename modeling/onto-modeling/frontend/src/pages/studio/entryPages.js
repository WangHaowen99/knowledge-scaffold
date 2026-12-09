// Follow server cursors so local filtering and relation pickers see every entry.
export async function allEntryPages(load) {
  const items = [];
  const cursors = new Set();
  let cursor;
  let first;
  do {
    const page = await load({ limit: 200, ...(cursor ? { cursor } : {}) });
    first ??= page;
    items.push(...(page.items || []));
    cursor = page.next_cursor;
    if (cursor && cursors.has(cursor)) throw new Error('条目分页未前进，请重试');
    if (cursor) cursors.add(cursor);
  } while (cursor);
  return { ...first, items, next_cursor: null };
}
