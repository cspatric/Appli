/**
 * Editing one section of the profile.
 *
 * The section is held as a local draft while it is being edited and sent whole
 * on save, which is what the API takes: records with an id are updated, new ones
 * created, missing ones removed. That means adding a row, reordering and
 * deleting are all the same operation, and none of them touches the server until
 * somebody says so.
 *
 * `dirty` exists so the save button can be honest about whether there is
 * anything to save.
 */
import { useCallback, useEffect, useMemo, useState } from 'react';

import { api, type EditableSection, type ProfileSectionUpdate } from '../api/client';

export type SaveState = 'idle' | 'saving' | 'saved' | 'error';

export interface Editor<T> {
  draft: T;
  dirty: boolean;
  state: SaveState;
  error: string | null;
  set: (next: T) => void;
  save: () => Promise<void>;
  reset: () => void;
}

export function useProfileEditor<T>(
  section: EditableSection,
  initial: T,
  toBody: (draft: T) => ProfileSectionUpdate,
  onSaved: () => void,
  language = 'en',
): Editor<T> {
  const [draft, setDraft] = useState<T>(initial);
  const [state, setState] = useState<SaveState>('idle');
  const [error, setError] = useState<string | null>(null);

  // A fresh profile arriving from the server replaces a draft nobody has
  // touched, and leaves an edit in progress alone.
  const pristine = useMemo(() => JSON.stringify(initial), [initial]);
  useEffect(() => {
    setDraft((current) => (JSON.stringify(current) === pristine ? current : current));
  }, [pristine]);

  const dirty = JSON.stringify(draft) !== pristine;

  const set = useCallback((next: T) => {
    setDraft(next);
    setState('idle');
    setError(null);
  }, []);

  const reset = useCallback(() => {
    setDraft(JSON.parse(pristine) as T);
    setState('idle');
    setError(null);
  }, [pristine]);

  const save = useCallback(async () => {
    setState('saving');
    setError(null);

    try {
      await api.saveProfileSection(section, toBody(draft), language);
      setState('saved');
      onSaved();
      setTimeout(() => setState((current) => (current === 'saved' ? 'idle' : current)), 2000);
    } catch (failure) {
      setState('error');
      setError(failure instanceof Error ? failure.message : 'Não consegui salvar.');
    }
  }, [section, toBody, draft, language, onSaved]);

  return { draft, dirty, state, error, set, save, reset };
}
