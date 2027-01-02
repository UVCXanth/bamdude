/**
 * The language before anybody has signed in, or chosen one: the browser's.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

async function first(languages: string[]) {
  vi.spyOn(navigator, 'languages', 'get').mockReturnValue(languages);
  vi.spyOn(navigator, 'language', 'get').mockReturnValue(languages[0]);
  vi.resetModules();
  return (await import('../../i18n')).default.resolvedLanguage;
}

describe('the first language', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.lang = 'en';
  });
  afterEach(() => {
    vi.restoreAllMocks();
    localStorage.clear();
  });

  it.each([
    ['a phone, which names the region and nothing else', ['uk-UA'], 'uk'],
    ['a browser on a computer', ['uk-UA', 'uk', 'en-US', 'en'], 'uk'],
    ['English', ['en-GB'], 'en'],
    ['a language we do not speak', ['de-DE', 'de'], 'en'],
  ])('%s', async (_, languages, expected) => {
    expect(await first(languages)).toBe(expected);
  });
});
