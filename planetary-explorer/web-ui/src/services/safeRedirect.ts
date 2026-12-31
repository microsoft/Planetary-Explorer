// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

/**
 * Safe-navigation helpers.
 *
 * Centralizes validation for any `window.location.href` (or similar)
 * assignment whose target originates from a value this app did not
 * construct itself (e.g. an API response field). Assigning an
 * unvalidated string directly to `window.location.href` is an open
 * redirect at best (any attacker-controlled cross-origin URL) and,
 * depending on the browser/scheme, can also be worse (e.g. a
 * `javascript:` URI). Every such assignment in this codebase should go
 * through `safeRedirect()` instead of setting `window.location.href`
 * directly.
 */

/**
 * Returns true if `target` is safe to assign to `window.location.href`:
 * a same-document-relative path that starts with a single `/` and is not
 * protocol-relative (`//host/...`, which the browser resolves as an
 * absolute URL to an arbitrary host) or otherwise disguised as absolute
 * (e.g. `/\evil.com`, which some browsers normalize to `//evil.com`).
 *
 * Absolute `https://`/`http://` URLs are only allowed when their origin
 * matches `window.location.origin` exactly (same-origin navigation to a
 * fully-qualified URL is equivalent to a relative one and is allowed for
 * convenience); any other origin, and any other scheme (`javascript:`,
 * `data:`, `vbscript:`, etc.), is rejected.
 */
export function isSafeRedirectTarget(target: unknown): target is string {
  if (typeof target !== 'string' || target.length === 0) {
    return false;
  }

  // Reject whitespace/control-character tricks some browsers tolerate
  // when parsing a URL (e.g. a leading tab/newline before `javascript:`).
  if (/[\x00-\x1f\s]/.test(target.slice(0, 1))) {
    return false;
  }

  // Try parsing as an absolute URL first (using the current origin as
  // the base so a genuinely relative path parses too).
  let parsed: URL;
  try {
    parsed = new URL(target, window.location.origin);
  } catch {
    return false;
  }

  // Only ever allow http/https destinations -- blocks javascript:, data:,
  // vbscript:, file:, etc. outright regardless of anything else below.
  if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
    return false;
  }

  // Must resolve to the same origin as the current page. A relative path
  // like "/geocopilot" resolves against window.location.origin above and
  // will naturally satisfy this; an absolute cross-origin URL (or a
  // protocol-relative "//evil.com/..." input, which URL() also resolves
  // using its own scheme/host) will not.
  if (parsed.origin !== window.location.origin) {
    return false;
  }

  return true;
}

/**
 * Navigate the browser to `target` via `window.location.href`, but only
 * if it passes `isSafeRedirectTarget()`. Returns true if the navigation
 * was performed, false if `target` was rejected (in which case the
 * caller should decide on a safe fallback, e.g. navigating to a known
 * relative route instead).
 */
export function safeRedirect(target: unknown): boolean {
  if (!isSafeRedirectTarget(target)) {
    console.warn('[safeRedirect] Rejected unsafe redirect target:', target);
    return false;
  }
  window.location.href = target;
  return true;
}
