export const list = value => Array.isArray(value) ? value : [];

export function safeURL(value) {
  if (typeof value !== 'string') return null;
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) && !url.username && !url.password ? url.href : null;
  } catch { return null; }
}

export function filterDatasets(datasets, {catalog = '', query = '', language = '', licence = ''} = {}) {
  const terms = query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  return list(datasets).filter(d => {
    const text = [d.id, d.title, d.description, d.publisher?.name, ...list(d.spatial), ...list(d.themes), ...list(d.keywords)].join(' ').toLocaleLowerCase();
    return (!catalog || (catalog === '__root__' ? !d.catalog : d.catalog === catalog))
      && (!language || list(d.languages).includes(language))
      && (!licence || (licence === 'url' ? Boolean(d.licence) : !d.licence))
      && terms.every(term => text.includes(term));
  });
}

export function filterDocuments(documents, query = '') {
  const terms = query.toLocaleLowerCase().trim().split(/\s+/).filter(Boolean);
  return list(documents).filter(d => {
    const text = [d.title, d.language, ...list(d.tags)].join(' ').toLocaleLowerCase();
    return terms.every(term => text.includes(term));
  });
}

export function searchParams(question, k, language, tag) {
  const q = question.trim();
  if (q.length < 2 || q.length > 2000) throw new Error('Enter a question between 2 and 2000 characters.');
  const params = new URLSearchParams({q, k: String(k)});
  if (language) params.set('language', language);
  if (tag) params.set('tag', tag);
  return params;
}

// External catalogs: managed by admins in the broker; the catalog checks the role again on every change.
export const isAdmin = me => list(me?.roles).includes('admin');

const plural = (n, word) => `${n} ${word}${n === 1 ? '' : 's'}`;

export function syncLabel(c) {
  const kept = list(c.datasets).length, skipped = list(c.skipped).length;
  if (c.status === 'failed') return `failed: ${c.error} · ${plural(kept, 'dataset')} kept`;
  if (c.status !== 'ok') return c.status || 'never synced';
  return `ok · ${plural(kept, 'dataset')}${skipped ? ` · ${skipped} skipped` : ''}`;
}

export const everyLabel = minutes => minutes % 60 === 0 ? `${minutes / 60} h` : `${minutes} min`;

// Fields of the "add document" forms as the hub expects them: trimmed, empty ones left out, tags as a list.
export function documentMeta(fields) {
  const meta = {};
  for (const [key, value] of Object.entries(fields)) {
    const text = String(value ?? '').trim();
    if (key === 'tags') {
      const tags = text.split(',').map(t => t.trim()).filter(Boolean);
      if (tags.length) meta.tags = tags;
    } else if (text) meta[key] = text;
  }
  return meta;
}
