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
    // The fallback decision must be made exactly once per fetch, not
    // inside a setState functional updater (React may invoke updaters
    // more than once, e.g. under StrictMode).
    expect(onModelChange).toHaveBeenCalledTimes(1);
  });

  it('skips an unavailable isDefault entry when falling back, same precedence as the server', async () => {
    // model_family.resolve_fallback_model_id never returns a deployment
    // that's isAvailable=false, even if it's marked isDefault (e.g.
    // still provisioning) -- the client-side fallback must match that
    // precedence exactly, not just prefer isDefault regardless of
    // availability.
    localStorage.setItem('planetaryexplorer-model', 'retired-deployment');
    const onModelChange = vi.fn();

    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'provisioning-model', modelName: 'gpt-5.1', isAvailable: false, isDefault: true, source: 'arm' },
          { id: 'gpt-4o-mini', modelName: 'gpt-4o-mini', isAvailable: true, isDefault: false, source: 'arm' },
        ],
      })
    );

    render(<ModelSelector selectedModel="retired-deployment" onModelChange={onModelChange} />);

    await waitFor(() => {
      expect(onModelChange).toHaveBeenCalledWith('gpt-4o-mini');
    });
    expect(onModelChange).not.toHaveBeenCalledWith('provisioning-model');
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
