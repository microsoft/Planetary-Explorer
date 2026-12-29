import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom';
import LandingPage from '../LandingPage';

// LandingPage previously rendered <ModelSelector apiBaseUrl={...} />
// with no selectedModel/onModelChange props -- ModelSelector fetches
// its own default on mount in that case, which silently overwrote
// whatever model the user (or App.tsx's own localStorage-backed state)
// had previously selected every time this page rendered, and any
// selection made here never propagated back up to App.tsx. These tests
// pin that both props are actually threaded through to ModelSelector.

vi.mock('../../services/authHelper', () => ({
  authenticatedFetch: vi.fn(),
  getUserInfo: vi.fn().mockResolvedValue(null),
}));

import { authenticatedFetch } from '../../services/authHelper';

const mockedFetch = authenticatedFetch as unknown as ReturnType<typeof vi.fn>;

function jsonResponse(body: unknown, ok = true) {
  return { ok, json: async () => body } as Response;
}

describe('LandingPage model selection wiring', () => {
  beforeEach(() => {
    localStorage.clear();
    mockedFetch.mockReset();
    // LandingPage also renders STACInfoButton and HealthCheckInfo,
    // which independently call authenticatedFetch on mount -- give
    // every call a harmless default response so only the test-specific
    // mockResolvedValueOnce() below (consumed first, by ModelSelector's
    // own effect, which is also the first of these siblings to mount)
    // drives the assertions actually under test here.
    mockedFetch.mockResolvedValue(jsonResponse({}));
  });

  it('passes selectedModel through to ModelSelector instead of letting it pick its own default', async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'gpt-5', modelName: 'gpt-5', isAvailable: true, isDefault: true, source: 'arm' },
          { id: 'gpt-4o-mini', modelName: 'gpt-4o-mini', isAvailable: true, isDefault: false, source: 'arm' },
        ],
      })
    );

    render(<LandingPage onEnter={vi.fn()} selectedModel="gpt-4o-mini" onModelChange={vi.fn()} />);

    // Open the dropdown and confirm the previously-selected model (NOT
    // the server's own isDefault entry) is the one marked selected.
    const button = screen.getByText('Models');
    button.click();

    await waitFor(() => {
      expect(screen.getByText('GPT-4o Mini').closest('li')).toHaveClass('selected');
    });
    expect(screen.getByText('GPT-5').closest('li')).not.toHaveClass('selected');
  });

  it('forwards onModelChange so a selection made here is lifted back to the caller', async () => {
    mockedFetch.mockResolvedValueOnce(
      jsonResponse({
        models: [
          { id: 'gpt-5', modelName: 'gpt-5', isAvailable: true, isDefault: true, source: 'arm' },
          { id: 'gpt-4o-mini', modelName: 'gpt-4o-mini', isAvailable: true, isDefault: false, source: 'arm' },
        ],
      })
    );
    const onModelChange = vi.fn();

    render(<LandingPage onEnter={vi.fn()} selectedModel="gpt-5" onModelChange={onModelChange} />);

    screen.getByText('Models').click();
    await waitFor(() => screen.getByText('GPT-4o Mini'));
    screen.getByText('GPT-4o Mini').click();

    expect(onModelChange).toHaveBeenCalledWith('gpt-4o-mini');
  });
});
