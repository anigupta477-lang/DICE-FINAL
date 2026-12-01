import { describe, expect, it } from 'vitest';
import { formatRamBytes } from './formatRam';

describe('formatRamBytes', () => {
  it('returns Unavailable for null, undefined, NaN, or negative values', () => {
    expect(formatRamBytes(null)).toBe('Unavailable');
    expect(formatRamBytes(undefined)).toBe('Unavailable');
    expect(formatRamBytes(Number.NaN)).toBe('Unavailable');
    expect(formatRamBytes(-1024)).toBe('Unavailable');
  });

  it('formats bytes, KB, MB, and GB with units', () => {
    expect(formatRamBytes(512)).toBe('512 B');
    expect(formatRamBytes(1536)).toBe('1.5 KB');
    expect(formatRamBytes(42 * 1024 * 1024)).toBe('42.0 MB');
    expect(formatRamBytes(2.5 * 1024 * 1024 * 1024)).toBe('2.50 GB');
  });
});
