// Which catalog a browser language or ?lang= value selects.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import test from 'node:test';

const source = readFileSync(new URL('../src/lib/i18n.svelte.js', import.meta.url), 'utf8')
  .replace('$state(', '(');
const { matchLocale } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString('base64')}`
);

test('tags select the closest catalog', () => {
  const expected = {
    'zh-TW': 'zh_TW', 'zh-Hant-HK': 'zh_TW', zh_TW: 'zh_TW', 'zh-CN': 'zh_CN', zh: 'zh_CN',
    'pt-PT': 'pt', 'pt-BR': 'pt_BR', 'fi-FI': 'fi', 'fil-PH': 'fil', no: 'nb', 'en-US': 'en',
    JA: 'ja', xx: '', '': '',
  };
  for (const [tag, locale] of Object.entries(expected)) {
    assert.equal(matchLocale(tag), locale, tag);
  }
  assert.equal(matchLocale(null), '');
});
