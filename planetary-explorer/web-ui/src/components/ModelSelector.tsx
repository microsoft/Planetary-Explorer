// Copyright (c) Microsoft Corporation.
// Licensed under the MIT license.

import React, { useState, useEffect, useRef } from 'react';
import './ModelSelector.css';
import { authenticatedFetch } from '../services/authHelper';

interface ModelOption {
  id: string;
  name: string;
  isDefault?: boolean;
  isAvailable?: boolean;
}

// Shape returned by GET /api/models (model_discovery.py). `modelName` is
// the real underlying model (used server-side for reasoning_effort/
// temperature routing, e.g. a deployment "analyst" backed by "gpt-5.1")
// -- distinct from this component's display-oriented `name` field, which
// `_friendlyModelName` below derives from it. `source` distinguishes a
// live ARM-verified entry from a static placeholder; not yet surfaced in
// the UI, but kept on hand for a future "configuration may be out of
// date" affordance.
interface ApiModelEntry {
  id: string;
  modelName?: string;
  isAvailable?: boolean;
  isDefault?: boolean;
  source?: 'arm' | 'static';
}

interface ModelSelectorProps {
  onModelChange?: (modelId: string) => void;
  selectedModel?: string;
  apiBaseUrl?: string;
}

// Used only until the first successful /api/models response -- never
// the final state once that call resolves (even if it resolves to the
// server's own static fallback list, which may differ from this one,
// e.g. a bring-your-own-OpenAI deployment advertising 'gpt-4o' instead).
const DEFAULT_MODELS: ModelOption[] = [
  {
    id: 'gpt-5',
    name: 'GPT-5',
    isDefault: true,
    isAvailable: true
  }
];

// Best-effort human-friendly label for a deployment, derived from its
// real underlying model name when known (falls back to the deployment
// id itself for an unrecognized/custom model name, e.g. a future model
// this allowlist hasn't been updated for yet -- never hides a model
// just because we don't have a pretty name for it).
function _friendlyModelName(id: string, modelName: string | undefined): string {
  const key = (modelName || id).toLowerCase();
  const KNOWN: Record<string, string> = {
    'gpt-5': 'GPT-5',
    'gpt-5-mini': 'GPT-5 Mini',
    'gpt-5-nano': 'GPT-5 Nano',
    'gpt-5-pro': 'GPT-5 Pro',
    'gpt-5-codex': 'GPT-5 Codex',
    'gpt-5.1': 'GPT-5.1',
    'gpt-5.2': 'GPT-5.2',
    'gpt-4o': 'GPT-4o',
    'gpt-4o-mini': 'GPT-4o Mini',
    'gpt-4.1': 'GPT-4.1',
    'gpt-4.1-mini': 'GPT-4.1 Mini',
    'o1': 'o1',
    'o3': 'o3',
    'o3-mini': 'o3 Mini',
    'o4-mini': 'o4 Mini',
  };
  return KNOWN[key] || id;
}

function _toModelOptions(entries: ApiModelEntry[]): ModelOption[] {
  return entries
    .filter((entry) => typeof entry.id === 'string' && entry.id.length > 0)
    .map((entry) => ({
      id: entry.id,
      name: _friendlyModelName(entry.id, entry.modelName),
      isDefault: Boolean(entry.isDefault),
      // Absent isAvailable is treated as available (matches the
      // server's own default -- model_discovery.py's static fallback
      // always sets this explicitly, but guard here in case a future
      // response shape ever omits it).
      isAvailable: entry.isAvailable !== false,
    }));
}

const ModelSelector: React.FC<ModelSelectorProps> = ({ onModelChange, selectedModel, apiBaseUrl = '' }) => {
  const [isOpen, setIsOpen] = useState(false);
  const [models, setModels] = useState<ModelOption[]>(DEFAULT_MODELS);
  const [currentModel, setCurrentModel] = useState<string>(
    selectedModel || DEFAULT_MODELS.find(m => m.isDefault)?.id || 'gpt-5'
  );
  const dropdownRef = useRef<HTMLDivElement>(null);
  // Mirrors `currentModel` so the fetch effect below (which only
  // depends on `apiBaseUrl`, not `currentModel`) can read the LATEST
  // selection synchronously instead of a stale value captured in its
  // closure from the render it was created in. Kept in sync via the
  // dedicated effect immediately below.
  const currentModelRef = useRef(currentModel);
  useEffect(() => {
    currentModelRef.current = currentModel;
  }, [currentModel]);

  // Fetch the live, server-resolved model list (ARM discovery + static
  // fallback -- model_discovery.py, PR #50) rather than inferring
  // availability from /api/health's generic "is Azure OpenAI configured
  // at all" status, which could only ever confirm/deny a single
  // hardcoded 'gpt-5' entry and had no way to learn about any other
  // deployment (e.g. a bring-your-own-OpenAI account's 'gpt-4o').
  useEffect(() => {
    let cancelled = false;

    const fetchAvailableModels = async () => {
      try {
        const response = await authenticatedFetch(`${apiBaseUrl}/api/models`);
        if (!response.ok) {
          // Non-2xx (including a 401/403 from auth middleware, or a 5xx
          // if the endpoint itself fails) -- keep whatever model list is
          // already showing (DEFAULT_MODELS on first failure, or the
          // last successfully fetched list on a later failed refresh)
          // rather than clearing the dropdown to empty.
          return;
        }
        const data: { models?: ApiModelEntry[] } = await response.json();
        if (cancelled || !Array.isArray(data.models) || data.models.length === 0) {
          return;
        }
        const options = _toModelOptions(data.models);
        if (options.length === 0) {
          return;
        }
        setModels(options);

        // Fall back (same precedence as model_family.resolve_fallback_
        // model_id server-side: the isAvailable entry marked isDefault,
        // else the first isAvailable entry, else -- only if literally
        // nothing is available -- the first entry regardless) whenever
        // the current selection either isn't in the live list at all, OR
        // is present but isAvailable=false. The isAvailable=false case
        // matters just as much as "missing": validate_and_resolve_model
        // server-side also filters to isAvailable models before ever
        // considering a match, so a selection that's merely temporarily
        // unavailable (e.g. still provisioning) would otherwise show as
        // "selected"/checked in this dropdown while every actual
        // /api/query submission silently resolves to a different model
        // -- UI state and real behavior would disagree. Filtering by
        // isAvailable BEFORE picking the fallback itself is also
        // required -- `options.find(isDefault) || options[0]` would
        // ignore availability entirely and could select/auto-fall-back-
        // to a deployment that's still provisioning, which the server
        // would never do.
        //
        // Reads currentModelRef.current (NOT the `currentModel` state
        // variable closed over by this effect, which only depends on
        // `apiBaseUrl` and would therefore be stale after the first
        // render) and decides the fallback synchronously, calling
        // setCurrentModel with a plain value and onModelChange
        // immediately after -- deliberately NOT inside a setState
        // functional updater, since React requires updater functions to
        // be pure (no side effects) and may invoke them more than once
        // (React 18 StrictMode deliberately double-invokes updaters in
        // development to catch exactly this), and the updater's body
        // isn't guaranteed to run synchronously when setCurrentModel is
        // called, so reading a variable it assigns on the very next
        // line is a race.
        const prevModel = currentModelRef.current;
        const prevEntry = options.find((m) => m.id === prevModel);
        if (!prevEntry || !prevEntry.isAvailable) {
          const available = options.filter((m) => m.isAvailable);
          const serverDefault =
            available.find((m) => m.isDefault) || available[0] || options[0];
          currentModelRef.current = serverDefault.id;
          setCurrentModel(serverDefault.id);
          onModelChange?.(serverDefault.id);
        }
      } catch (err) {
        console.error('Failed to fetch available models:', err);
      }
    };

    fetchAvailableModels();
    // Refresh periodically -- mirrors model_discovery.py's own 45s
    // process-wide cache TTL server-side (PR #50/#51), so polling more
    // often than that would just repeatedly hit the server's own cached
    // value rather than ever observing fresher data.
    const interval = setInterval(fetchAvailableModels, 45000);
    return () => {
      cancelled = true;
      clearInterval(interval);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apiBaseUrl]);

  // Close dropdown when clicking outside
  useEffect(() => {
    const handleClickOutside = (event: MouseEvent) => {
      if (dropdownRef.current && !dropdownRef.current.contains(event.target as Node)) {
        setIsOpen(false);
      }
    };

    document.addEventListener('mousedown', handleClickOutside);
    return () => document.removeEventListener('mousedown', handleClickOutside);
  }, []);

  // Store model preference in localStorage
  useEffect(() => {
    localStorage.setItem('planetaryexplorer-model', currentModel);
  }, [currentModel]);

  // NOTE: no separate "load from localStorage on mount" effect here --
  // restoring a saved selection is the CALLER's responsibility: the
  // caller (App.tsx) reads localStorage itself and passes the result in
  // via the `selectedModel` prop, which seeds `currentModel`'s initial
  // state above. This component only ever adjusts `currentModel` away
  // from that prop value when the fetchAvailableModels effect finds the
  // selection isn't present/available in the live list, falling back to
  // the server's declared default in that case.

  const handleModelSelect = (modelId: string) => {
    const model = models.find(m => m.id === modelId);
    // Only allow selecting available models
    if (model?.isAvailable) {
      setCurrentModel(modelId);
      setIsOpen(false);
      onModelChange?.(modelId);
    }
  };

  const currentModelInfo = models.find(m => m.id === currentModel);

  return (
    <div className="model-selector" ref={dropdownRef}>
      <div 
        className="model-selector-button"
        onClick={() => setIsOpen(!isOpen)}
        aria-expanded={isOpen}
        aria-haspopup="listbox"
        title="Deployed model status"
      >
        <span className="model-selector-label">Models</span>
      </div>
      
      {isOpen && (
        <div className="model-dropdown">
          <ul className="model-list" role="listbox">
            {models.map((model) => (
              <li
                key={model.id}
                className={`model-option ${currentModel === model.id ? 'selected' : ''} ${!model.isAvailable ? 'unavailable' : ''}`}
                onClick={() => handleModelSelect(model.id)}
                role="option"
                aria-selected={currentModel === model.id}
                aria-disabled={!model.isAvailable}
                style={{ opacity: model.isAvailable ? 1 : 0.5 }}
              >
                <span className="model-option-name">{model.name}</span>
                <span 
                  className="model-availability-dot"
                  style={{ 
                    backgroundColor: model.isAvailable ? '#4CAF50' : '#F44336',
                    width: '6px',
                    height: '6px',
                    borderRadius: '50%',
                    marginLeft: '8px',
                    display: 'inline-block'
                  }}
                  title={model.isAvailable ? 'Available' : 'Not Deployed'}
                />
                {currentModel === model.id && <span className="check-mark">✓</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
};

export default ModelSelector;
