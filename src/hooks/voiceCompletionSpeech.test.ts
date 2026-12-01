import { describe, expect, it } from 'vitest';
import { formatResearchCompletedSpeech } from './useOrbState';

describe('formatResearchCompletedSpeech', () => {
  it('speaks validation passed when passed is true', () => {
    expect(
      formatResearchCompletedSpeech({
        passed: true,
        validationStatus: 'passed',
        validationIssues: [],
      }),
    ).toBe('Research complete. All sources reviewed and validation passed.');
  });

  it('speaks validation failed with issue count when passed is false', () => {
    expect(
      formatResearchCompletedSpeech({
        passed: false,
        validationStatus: 'failed',
        validationIssues: ['Duplicate source ID: src-1', 'Unsupported citation'],
      }),
    ).toBe(
      'Research complete, but validation failed with 2 issues. Please review the flagged items.',
    );
  });

  it('speaks validation failed without count when validationIssues is empty', () => {
    expect(
      formatResearchCompletedSpeech({
        passed: false,
        validationStatus: 'failed',
      }),
    ).toBe('Research complete, but validation failed. Please review the flagged issues.');
  });
});
