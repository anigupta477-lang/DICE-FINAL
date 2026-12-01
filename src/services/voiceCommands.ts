export type ParsedVoiceCommand =
  | { type: 'research'; query: string }
  | { type: 'save_highlight' }
  | { type: 'next_source' }
  | { type: 'skip_source' }
  | { type: 'stop_research' }
  | { type: 'explain'; prompt: string }
  | { type: 'query'; query: string }
  | { type: 'empty' };

function stripEdgePunctuation(text: string): string {
  return text.trim().replace(/^[\s"'`]+|[\s"'`]+$/g, '').replace(/[.!?]+$/, '').trim();
}

/**
 * Deterministic voice command router.
 * Known commands map to existing DICE actions; unknown speech falls back to a normal query.
 */
export function parseVoiceCommand(transcript: string): ParsedVoiceCommand {
  const raw = transcript.trim();
  if (!raw) {
    return { type: 'empty' };
  }

  const normalized = stripEdgePunctuation(raw).toLowerCase();
  if (!normalized) {
    return { type: 'empty' };
  }

  if (
    normalized === 'save this highlight' ||
    normalized === 'save highlight' ||
    normalized === 'save the highlight'
  ) {
    return { type: 'save_highlight' };
  }

  if (
    normalized === 'next source' ||
    normalized === 'open next source' ||
    normalized === 'open the next source' ||
    normalized === 'go to next source' ||
    normalized === 'go to the next source'
  ) {
    return { type: 'next_source' };
  }

  if (
    normalized === 'skip this source' ||
    normalized === 'skip source' ||
    normalized === 'skip the source'
  ) {
    return { type: 'skip_source' };
  }

  if (
    normalized === 'stop research' ||
    normalized === 'cancel research' ||
    normalized === 'stop the research'
  ) {
    return { type: 'stop_research' };
  }

  if (normalized === 'explain this' || normalized.startsWith('explain this ') || normalized.startsWith('explain ')) {
    return { type: 'explain', prompt: stripEdgePunctuation(raw) || 'Explain this' };
  }

  const researchMatch = raw.match(/^research\s+(.+)$/i);
  if (researchMatch) {
    const topic = stripEdgePunctuation(researchMatch[1]);
    if (topic) {
      return { type: 'research', query: topic };
    }
  }

  return { type: 'query', query: stripEdgePunctuation(raw) };
}
