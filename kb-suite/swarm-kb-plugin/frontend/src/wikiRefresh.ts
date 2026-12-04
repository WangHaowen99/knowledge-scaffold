/** A response belongs to one selection and one refresh, even after switching back. */
export function wikiRequests() {
  let selected = '';
  let revision = 0;
  return {
    select: (key: string) => {
      if (key !== selected) {
        selected = key;
        revision++;
      }
    },
    selected: (key: string) => key === selected,
    begin: (key: string) => {
      if (key !== selected) return () => false;
      const request = ++revision;
      return () => key === selected && request === revision;
    },
    invalidate: () => { revision++; },
  };
}
