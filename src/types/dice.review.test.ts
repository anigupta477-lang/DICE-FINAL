import { describe, expect, it } from 'vitest';
import { createInitialDiceState, deriveOrbVisualState } from './dice';

describe('deriveOrbVisualState review state', () => {
  const base = createInitialDiceState();
  const withResearch = (state: 'awaiting_review' | 'reviewing') => ({
    ...base,
    research: { ...base.research, state },
  });

  it.each(['awaiting_review', 'reviewing'] as const)('maps %s to review, not working', (s) => {
    expect(deriveOrbVisualState(withResearch(s))).toBe('review');
    expect(deriveOrbVisualState(withResearch(s))).not.toBe('working');
  });

  it('lets voice states take priority over review', () => {
    const state = withResearch('reviewing');
    expect(
      deriveOrbVisualState({ ...state, voice: { ...state.voice, state: 'speaking' } }),
    ).toBe('speaking');
    expect(deriveOrbVisualState({ ...state, listening: true })).toBe('listening');
    expect(
      deriveOrbVisualState({ ...state, voice: { ...state.voice, state: 'thinking' } }),
    ).toBe('processing');
  });
});
