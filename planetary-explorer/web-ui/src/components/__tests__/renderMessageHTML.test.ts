// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

import { describe, it, expect } from 'vitest';
import { renderMessageHTML } from '../Chat';

describe('renderMessageHTML (DOM XSS regression)', () => {
  it('escapes a literal <script> tag instead of passing it through', () => {
    const html = renderMessageHTML('<script>alert(1)</script>');
    expect(html).not.toContain('<script>');
    expect(html.toLowerCase()).not.toContain('<script');
  });

  it('escapes an <img onerror=...> payload', () => {
    const html = renderMessageHTML('<img src=x onerror="alert(1)">');
    expect(html).not.toContain('<img');
    // The literal text `onerror=` is fine to appear as inert, escaped
    // text (e.g. "&lt;img ... onerror=&quot;alert(1)&quot;&gt;") -- what
    // matters is that it's never part of a live HTML attribute, i.e.
    // there's no unescaped `<img` tag for it to attach to.
    expect(html).toMatch(/&lt;img[^<>]*onerror=&quot;/);
  });

  it('escapes inline event handlers smuggled via plain text', () => {
    const html = renderMessageHTML('<div onmouseover="alert(1)">hover me</div>');
    expect(html).not.toContain('<div onmouseover');
  });

  it('still renders markdown bold/italic/code as the intended trusted tags', () => {
    const html = renderMessageHTML('**bold** and _italic_ and `code`');
    expect(html).toContain('<strong>bold</strong>');
    expect(html).toContain('<em>italic</em>');
    expect(html).toContain('<code');
  });

  it('still renders [text](url) markdown links for http(s) URLs', () => {
    const html = renderMessageHTML('[docs](https://example.com/docs)');
    expect(html).toContain('<a href="https://example.com/docs"');
  });

  it('preserves target="_blank" and rel="noopener" on generated links through DOMPurify', () => {
    // Regression test: DOMPurify's ALLOWED_URI_REGEXP is applied to every
    // URI-like attribute value, not just `href` -- without
    // ADD_URI_SAFE_ATTR for target/rel, DOMPurify strips both attributes
    // because their values ("_blank", "noopener") don't match the
    // http(s)-only regex, silently turning every link into a same-tab
    // navigation away from the app.
    const markdownLink = renderMessageHTML('[docs](https://example.com/docs)');
    expect(markdownLink).toContain('target="_blank"');
    expect(markdownLink).toContain('rel="noopener"');

    const autolinked = renderMessageHTML('see https://example.com/page for details');
    expect(autolinked).toContain('target="_blank"');
    expect(autolinked).toContain('rel="noopener"');
  });

  it('does not allow a javascript: URL into an href via markdown link syntax', () => {
    // The link regex only matches `(https?:...)`, so a javascript: target
    // never becomes a link in the first place -- but confirm it isn't
    // rendered as an anchor at all (just escaped literal text).
    const html = renderMessageHTML('[click me](javascript:alert(1))');
    expect(html).not.toContain('<a href="javascript:');
  });

  it('autolinks plain http(s) URLs', () => {
    const html = renderMessageHTML('see https://example.com/page for details');
    expect(html).toContain('<a href="https://example.com/page"');
  });

  it('does not swallow a trailing HTML entity into the autolinked URL/href', () => {
    // Regression test: a URL immediately followed by escaped punctuation
    // (e.g. a quoted URL like `"https://example.com"` in the source
    // text, which becomes `&quot;https://example.com&quot;` after the
    // escaping pass) must not have the closing `&quot;`/`&gt;`/etc.
    // entity reference swallowed into the match -- the old character
    // class included `&`, letters, and `;`, so entities immediately
    // after a URL were consumed as if they were URL characters.
    const quoted = renderMessageHTML('a link "https://example.com/page" in quotes');
    expect(quoted).toContain('<a href="https://example.com/page"');
    expect(quoted).not.toContain('https://example.com/page&quot;"');
    expect(quoted).not.toContain('href="https://example.com/page&quot;"');

    const beforeAngleBracket = renderMessageHTML('A < B and https://example.com/page');
    expect(beforeAngleBracket).toContain('<a href="https://example.com/page"');
  });

  it('does not swallow a trailing "**" bold-close marker into the autolinked URL/href', () => {
    // Regression test: `*` is a legal (if rare) URL character, so the
    // autolink char class includes it -- but without a guard against a
    // run of 2+ asterisks, a bold-wrapped URL like
    // `**https://example.com/page**` would have the trailing `**`
    // greedily consumed into the match before the bold-markdown
    // transform runs, producing a broken link with literal `**` baked
    // into the href/text instead of a clean autolink wrapped in
    // <strong>.
    const html = renderMessageHTML('**https://example.com/page**');
    expect(html).toContain('<a href="https://example.com/page"');
    expect(html).not.toContain('https://example.com/page**');
    expect(html).toContain('<strong>');
    expect(html).toContain('</strong>');
  });

  it('still allows a single trailing "*" as part of the URL itself', () => {
    // A lone trailing `*` (not a `**` pair) is plausibly part of the
    // URL and should not be treated as markdown bold syntax.
    const html = renderMessageHTML('see https://example.com/page* for details');
    expect(html).toContain('<a href="https://example.com/page*"');
  });

  it('escapes HTML-special characters in autolinked-adjacent text', () => {
    const html = renderMessageHTML('A < B and C > D, "quoted" & \'single\'');
    expect(html).toContain('&lt;');
    expect(html).toContain('&gt;');
    expect(html).toContain('&quot;');
    expect(html).toContain('&#39;');
    expect(html).toContain('&amp;');
  });

  it('only ever contains the tags this function is designed to emit', () => {
    const html = renderMessageHTML(
      '# Header\n- bullet one\n- bullet two\n**bold** `code` [link](https://example.com)\n<script>evil()</script>'
    );
    const tagNames = Array.from(html.matchAll(/<\/?([a-zA-Z0-9]+)/g)).map((m) => m[1].toLowerCase());
    const allowed = new Set(['a', 'div', 'span', 'strong', 'em', 'code', 'br']);
    for (const tag of tagNames) {
      expect(allowed.has(tag)).toBe(true);
    }
  });
});
