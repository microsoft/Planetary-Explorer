import '@testing-library/jest-dom';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

// Cleanup after each test
afterEach(() => {
  cleanup();
});

// Node 20+ defines its own experimental `globalThis.localStorage` (opt-in
// via --localstorage-file, otherwise a stub that warns/throws on access).
// On some Node/jsdom version combinations that native global can shadow --
// or otherwise break -- jsdom's own window.localStorage, leaving both
// `localStorage` and `window.localStorage` undefined inside the test
// environment even though a real browser (and jsdom's design) would
// provide a working Storage implementation. Component code calling the
// bare `localStorage` identifier (e.g. ModelSelector.tsx, App.tsx) would
// then throw at runtime in tests. Install a minimal, functional in-memory
// Storage polyfill whenever window.localStorage isn't already a real,
// working Storage instance, and alias the bare global to it -- this
// keeps real browsers/healthy jsdom environments using their own native
// implementation untouched (the guard only replaces a broken/missing one).
function _createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    getItem: (key: string) => (store.has(key) ? store.get(key)! : null),
    setItem: (key: string, value: string) => {
      store.set(key, String(value));
    },
    removeItem: (key: string) => {
      store.delete(key);
    },
    clear: () => {
      store.clear();
    },
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    get length() {
      return store.size;
    },
  } as Storage;
}

function _localStorageIsFunctional(): boolean {
  try {
    const ls = (window as any).localStorage;
    if (!ls || typeof ls.setItem !== 'function') return false;
    ls.setItem('__storage_test__', '1');
    ls.removeItem('__storage_test__');
    return true;
  } catch {
    return false;
  }
}

if (!_localStorageIsFunctional()) {
  const memoryStorage = _createMemoryStorage();
  Object.defineProperty(window, 'localStorage', {
    configurable: true,
    value: memoryStorage,
  });
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    value: memoryStorage,
  });
}

// Mock window.matchMedia
Object.defineProperty(window, 'matchMedia', {
  writable: true,
  value: (query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {}, // deprecated
    removeListener: () => {}, // deprecated
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => {},
  }),
});

// Mock IntersectionObserver
global.IntersectionObserver = class IntersectionObserver {
  constructor() {}
  disconnect() {}
  observe() {}
  takeRecords() {
    return [];
  }
  unobserve() {}
} as any;

// Mock ResizeObserver
global.ResizeObserver = class ResizeObserver {
  constructor() {}
  disconnect() {}
  observe() {}
  unobserve() {}
} as any;
