export type ParsedVoiceCommand =
  | { type: 'research'; query: string }
  | { type: 'save_highlight' }
  | { type: 'next_source' }
  | { type: 'skip_source' }
  | { type: 'stop_research' }
  /** Bare "stop": silences speech if it was playing, otherwise stops research. */
  | { type: 'stop' }
  | { type: 'stop_speaking' }
  | { type: 'explain'; prompt: string }
  | { type: 'query'; query: string }
  | { type: 'empty' };

type SimpleCommandType =
  | 'save_highlight'
  | 'next_source'
  | 'skip_source'
  | 'stop_research'
  | 'stop'
  | 'stop_speaking';

// Every pattern must match the whole utterance, so a question that merely starts with a
// command word stays a query.
const SIMPLE_COMMANDS: Array<[SimpleCommandType, RegExp]> = [
  [
    'save_highlight',
    /^(?:(?:save|keep|bookmark|capture|add)(?: (?:this|that|the|a|as a))* highlight|(?:save|highlight) (?:this|that|it)|highlight)$/,
  ],
  [
    'next_source',
    /^(?:(?:(?:go|move|skip|switch|jump)(?: on)?(?: to)? |(?:open|show|load)(?: me)? )?(?:the )?next(?: (?:source|one|page|result|article|link))?|move on)$/,
  ],
  [
    'skip_source',
    /^skip(?: it| this| that|(?: (?:this|that|the|current))* (?:source|one|page|result|article|link))?$/,
  ],
  [
    'stop_research',
    /^(?:stop|cancel|end|abort)(?: (?:the|this|that|my|current))* (?:research|researching|search|searching|session)$/,
  ],
  ['stop', /^stop(?: it| that| this)?$/],
  ['stop_speaking', /^(?:stop (?:talking|speaking|reading)|(?:be )?quiet|never ?mind|cancel)$/],
];

// "explain ..." only refers to what is on screen. "Explain quantum computing" is a query.
const EXPLAIN_PATTERN =
  /^(?:explain(?: this| that| it)?(?:(?: (?:the|this|that|current|active|latest|last|saved))* (?:source|page|article|paragraph|highlight|passage|section|part|quote|text|selection|one))?(?: to me)?(?: (?:again|briefly|simply|more|in simple terms|in plain english))?|what does (?:this|that) mean|what(?: is|'s) this about)$/;

const FILLER_WORDS = /\b(?:u+m+|u+h+|e+r+m*|h+m+|please|just)\b/g;
const LEADING_WORDS =
  /^(?:okay|ok|alright|all right|hey|hi|dice|so|now|well|and|yeah|yes|actually|can you|could you|would you|will you|i want you to|i'd like you to|let's|go ahead and)(?: |$)/;
const TRAILING_WORDS = /(?:^| )(?:thanks|thank you|now|for me|dice|okay|ok)$/;

/** Speech-to-text annotations such as "(background noise)" or "[music]". */
const AUDIO_EVENT_TAGS = /(^|\s)(?:\([a-z][a-z' -]*\)|\[[a-z][a-z' -]*\])(?=$|[\s.,!?])/gi;

const POLITE_PREFIX =
  /^(?:(?:um+|uh+|okay|ok|hey|so|dice|please|can you|could you|would you)(?:[\s,]+))+/i;

function stripEdgePunctuation(text: string): string {
  return text.trim().replace(/^[\s"'`]+|[\s"'`]+$/g, '').replace(/[.!?]+$/, '').trim();
}

/** Lower-cased utterance without punctuation, fillers and politeness, used only for matching. */
function normalizeForMatching(text: string): string {
  let result = text
    .toLowerCase()
    .replace(/’/g, "'")
    .replace(/[.,!?;:"“”…`-]+/g, ' ')
    .replace(FILLER_WORDS, ' ')
    .replace(/\s+/g, ' ')
    .trim();

  let previous: string;
  do {
    previous = result;
    result = result.replace(LEADING_WORDS, '').replace(TRAILING_WORDS, '').trim();
  } while (result !== previous);

  return result;
}

function parseResearch(text: string): ParsedVoiceCommand | null {
  const unprefixed = text.replace(POLITE_PREFIX, '');
  const match = unprefixed.match(/^research\s+(.+)$/i);
  if (!match) {
    return null;
  }
  // "Research shows X, is that true?" is a question about research, not the command.
  if (unprefixed === text && text.endsWith('?')) {
    return null;
  }
  const topic = stripEdgePunctuation(
    stripEdgePunctuation(match[1]).replace(/[\s,]+(?:please|thanks|thank you)$/i, ''),
  );
  if (!topic || /^(?:is|are|was|were|shows?|says?|suggests?|has|have|does|do)\b/i.test(topic)) {
    return null;
  }
  return { type: 'research', query: topic };
}

/**
 * Deterministic voice command router.
 * Known commands map to existing DICE actions; unknown speech falls back to a normal query.
 */
export function parseVoiceCommand(transcript: string): ParsedVoiceCommand {
  const raw = transcript.replace(AUDIO_EVENT_TAGS, '$1').replace(/\s+/g, ' ').trim();
  const normalized = normalizeForMatching(raw);
  if (!normalized) {
    return { type: 'empty' };
  }

  const simple = SIMPLE_COMMANDS.find(([, pattern]) => pattern.test(normalized));
  if (simple) {
    return { type: simple[0] };
  }

  if (EXPLAIN_PATTERN.test(normalized)) {
    return { type: 'explain', prompt: stripEdgePunctuation(raw) };
  }

  return parseResearch(raw) ?? { type: 'query', query: stripEdgePunctuation(raw) };
}

function clip(text: string | undefined, maxChars: number): string {
  const clean = (text ?? '').replace(/\s+/g, ' ').trim().replace(/[.]+$/, '');
  return clean.length > maxChars ? `${clean.slice(0, maxChars).trimEnd()}...` : clean;
}

/** Spoken and displayed when no language model can answer "explain this". */
export function buildExplainFallback(sourceTitle?: string, latestHighlight?: string): string {
  const title = clip(sourceTitle, 100);
  const highlight = clip(latestHighlight, 200);
  const parts = ["I can't generate an explanation right now."];
  if (title) parts.push(`Active source: ${title}.`);
  if (highlight) parts.push(`Latest highlight: ${highlight}.`);
  if (!title && !highlight) parts.push('There is no active source or highlight yet.');
  return parts.join(' ');
}
