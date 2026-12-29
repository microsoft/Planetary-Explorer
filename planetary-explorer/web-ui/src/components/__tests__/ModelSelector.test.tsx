import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom';
import ModelSelector from '../ModelSelector';

// ModelSelector now sources its live model list from GET /api/models
// (model_discovery.py, PR #50/#51) instead of inferring a single
// hardcoded 'gpt-5' entry's availability from /api/health. These tests
// exercise that wiring: localStorage persistence, falling back to the
// server's declared default when the saved/current selection isn't in
// the live list, tolerating a failed fetch, and respecting
// isAvailable=false (never selectable, never auto-selected as the
// fallback).

vi.mock('../../services/authHelper', () => ({
  authenticatedFetch: vi.fn(),
}));

import { authenticatedFetch } from '../../services/authHelper';

const mockedFetch = authenticatedFetch as unknown as ReturnType<typeof vi.fn>;

function jsonResponse(body: unknown, ok = true) {
  return {
    ok,
    json: async () => body,
  } as Response;
}

describe('ModelSelector', () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    localStorage.clear();
    mockedFetch.mockReset();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('renders the live /api/models list once the fetch resolves', async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'gpt-5', modelName: 'gpt-5', isAvailable: true, isDefault: true, source: 'arm' },
          { id: 'gpt-4o-mini', modelName: 'gpt-4o-mini', isAvailable: true, isDefault: false, source: 'arm' },
        ],
      })
    );

    render(<ModelSelector />);
    fireEvent.click(screen.getByText('Models'));

    await waitFor(() => {
      expect(screen.getByText('GPT-5')).toBeInTheDocument();
      expect(screen.getByText('GPT-4o Mini')).toBeInTheDocument();
    });

    expect(mockedFetch).toHaveBeenCalledWith(expect.stringContaining('/api/models'));
  });

  it('falls back to the server-declared default when the saved selection is no longer live', async () => {
    localStorage.setItem('planetaryexplorer-model', 'retired-deployment');
    const onModelChange = vi.fn();

    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'gpt-4o', modelName: 'gpt-4o', isAvailable: true, isDefault: true, source: 'static' },
        ],
      })
    );

    render(<ModelSelector selectedModel="retired-deployment" onModelChange={onModelChange} />);

    await waitFor(() => {
      expect(onModelChange).toHaveBeenCalledWith('gpt-4o');
    });
    expect(localStorage.getItem('planetaryexplorer-model')).toBe('gpt-4o');
    // Locks in the purity fix: the fallback decision/call must happen
    // exactly once, not inside a setState functional updater (which
    // React may invoke more than once, e.g. under StrictMode, and which
    // in practice did not even run synchronously enough for a prior,
    // broken version of this logic to read its own result).
    expect(onModelChange).toHaveBeenCalledTimes(1);
  });

  it('keeps showing the default list when the fetch fails, instead of clearing to empty', async () => {
    mockedFetch.mockRejectedValueOnce(new Error('network error'));

    render(<ModelSelector />);
    fireEvent.click(screen.getByText('Models'));

    await waitFor(() => {
      expect(screen.getByText('GPT-5')).toBeInTheDocument();
    });
  });

  it('keeps showing the current list when the fetch returns a non-ok response', async () => {
    mockedFetch.mockResolvedValueOnce(jsonResponse({ error: 'unauthorized' }, false));

    render(<ModelSelector />);
    fireEvent.click(screen.getByText('Models'));

    await waitFor(() => {
      expect(screen.getByText('GPT-5')).toBeInTheDocument();
    });
  });

  it('does not allow selecting an unavailable model', async () => {
    const onModelChange = vi.fn();
    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'gpt-5', modelName: 'gpt-5', isAvailable: true, isDefault: true, source: 'arm' },
          { id: 'gpt-5-pro', modelName: 'gpt-5-pro', isAvailable: false, isDefault: false, source: 'arm' },
        ],
      })
    );

    render(<ModelSelector onModelChange={onModelChange} />);
    fireEvent.click(screen.getByText('Models'));

    await waitFor(() => {
      expect(screen.getByText('GPT-5 Pro')).toBeInTheDocument();
    });

    onModelChange.mockClear();
    fireEvent.click(screen.getByText('GPT-5 Pro'));
    expect(onModelChange).not.toHaveBeenCalled();
  });

  it('refreshes the list again after the 45s poll interval', async () => {
    mockedFetch
      .mockResolvedValueOnce(
        jsonResponse({
          models: [{ id: 'gpt-5', modelName: 'gpt-5', isAvailable: true, isDefault: true, source: 'arm' }],
        })
      )
      .mockResolvedValueOnce(
        jsonResponse({
          models: [{ id: 'gpt-4o', modelName: 'gpt-4o', isAvailable: true, isDefault: true, source: 'arm' }],
        })
      );

    render(<ModelSelector />);

    await waitFor(() => {
      expect(mockedFetch).toHaveBeenCalledTimes(1);
    });

    await act(async () => {
      await vi.advanceTimersByTimeAsync(45000);
    });

    await waitFor(() => {
      expect(mockedFetch).toHaveBeenCalledTimes(2);
    });
  });
});
