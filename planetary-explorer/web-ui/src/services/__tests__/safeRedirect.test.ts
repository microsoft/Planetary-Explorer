// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import type { Mock } from 'vitest';
import { isSafeRedirectTarget, safeRedirect } from '../safeRedirect';

describe('isSafeRedirectTarget', () => {
  it('allows a same-origin relative path', () => {
    expect(isSafeRedirectTarget('/geocopilot?source=planetary_computer')).toBe(true);
  });

  it('allows a same-origin absolute URL', () => {
    expect(isSafeRedirectTarget(`${window.location.origin}/some/path`)).toBe(true);
  });

  it('rejects a cross-origin absolute URL', () => {
    expect(isSafeRedirectTarget('https://evil.example.com/phish')).toBe(false);
  });

  it('rejects a protocol-relative URL (resolves to a different host)', () => {
    expect(isSafeRedirectTarget('//evil.example.com/phish')).toBe(false);
  });

  it('rejects a javascript: URI', () => {
    expect(isSafeRedirectTarget('javascript:alert(document.cookie)')).toBe(false);
  });

  it('rejects a data: URI', () => {
    expect(isSafeRedirectTarget('data:text/html,<script>alert(1)</script>')).toBe(false);
  });

  it('rejects a backslash-disguised protocol-relative URL', () => {
    expect(isSafeRedirectTarget('/\\evil.example.com')).toBe(false);
  });

  it('rejects non-string / empty / nullish values', () => {
    expect(isSafeRedirectTarget(undefined)).toBe(false);
    expect(isSafeRedirectTarget(null)).toBe(false);
    expect(isSafeRedirectTarget('')).toBe(false);
    expect(isSafeRedirectTarget(123)).toBe(false);
    expect(isSafeRedirectTarget({})).toBe(false);
  });

  it('rejects a value with a leading control character before the scheme', () => {
    expect(isSafeRedirectTarget('\tjavascript:alert(1)')).toBe(false);
  });
});

describe('safeRedirect', () => {
  // jsdom doesn't implement real navigation and logs a noisy "Not
  // implemented: navigation" error (plus throws in some jsdom versions)
  // on an actual `location.href =` assignment. Stub the setter so the
  // safe-path test can assert `safeRedirect` tried to navigate without
  // depending on jsdom's navigation support -- the unsafe-path tests
  // don't need this since they assert navigation was NOT attempted.
  //
  // Explicitly typed as `(value: string) => void` -- `vi.fn()` with no
  // type argument infers an overly broad `Mock<Procedure | Constructable>`
  // in this vitest version, which `expect(...).toHaveBeenCalledWith(...)`
  // then rejects as "not callable" at the type level even though it
  // works fine at runtime.
  let hrefSetter: Mock<(value: string) => void>;

  beforeEach(() => {
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    hrefSetter = vi.fn<(value: string) => void>();
    // Build a fresh object rather than spreading `window.location` --
    // spreading flattens its `href` accessor into a plain data property,
    // which then collides with the `get href()`/`set href()` pair
    // declared below (TS2300: duplicate property name).
    const fakeLocation: Partial<Location> = {
      origin: 'http://localhost:3000',
      get href() {
        return 'http://localhost:3000/';
      },
      set href(value: string) {
        hrefSetter(value);
      },
    };
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: fakeLocation,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('performs navigation and returns true for a safe relative target', () => {
    const result = safeRedirect('/geocopilot?source=planetary_computer&query=x');
    expect(result).toBe(true);
    expect(hrefSetter).toHaveBeenCalledWith('/geocopilot?source=planetary_computer&query=x');
  });

  it('refuses navigation and returns false for an unsafe target', () => {
    const result = safeRedirect('https://evil.example.com/phish');
    expect(result).toBe(false);
    expect(hrefSetter).not.toHaveBeenCalled();
  });

  it('refuses navigation for a javascript: URI target', () => {
    const result = safeRedirect('javascript:alert(1)');
    expect(result).toBe(false);
    expect(hrefSetter).not.toHaveBeenCalled();
  });
});
