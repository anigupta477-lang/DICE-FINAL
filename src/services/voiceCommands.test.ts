import { describe, expect, it } from 'vitest';
import { buildExplainFallback, parseVoiceCommand } from './voiceCommands';

describe('parseVoiceCommand', () => {
  it('routes "Research [topic]" to a research command', () => {
    expect(parseVoiceCommand('Research quantum error correction.')).toEqual({
      type: 'research',
      query: 'quantum error correction',
    });
    expect(parseVoiceCommand('research Tauri v2 IPC')).toEqual({
      type: 'research',
      query: 'Tauri v2 IPC',
    });
  });

  it('routes highlight and source navigation commands deterministically', () => {
    expect(parseVoiceCommand('Save this highlight.')).toEqual({ type: 'save_highlight' });
    expect(parseVoiceCommand('save highlight')).toEqual({ type: 'save_highlight' });
    expect(parseVoiceCommand('Next source')).toEqual({ type: 'next_source' });
    expect(parseVoiceCommand('Open the next source!')).toEqual({ type: 'next_source' });
    expect(parseVoiceCommand('Skip this source')).toEqual({ type: 'skip_source' });
    expect(parseVoiceCommand('Stop research')).toEqual({ type: 'stop_research' });
    expect(parseVoiceCommand('Cancel research.')).toEqual({ type: 'stop_research' });
  });

  it('routes "Explain this" to Ollama explain', () => {
    expect(parseVoiceCommand('Explain this.')).toEqual({
      type: 'explain',
      prompt: 'Explain this',
    });
    expect(parseVoiceCommand('Explain this paragraph')).toEqual({
      type: 'explain',
      prompt: 'Explain this paragraph',
    });
  });

  it('treats unknown speech as a normal query instead of an action', () => {
    expect(parseVoiceCommand('What is the latest status of Fusion energy?')).toEqual({
      type: 'query',
      query: 'What is the latest status of Fusion energy',
    });
  });

  it('returns empty for blank transcripts', () => {
    expect(parseVoiceCommand('   ... ')).toEqual({ type: 'empty' });
  });

  it.each([
    ['Next source, please.', 'next_source'],
    ['Go next', 'next_source'],
    ['Um, can you open the next source please?', 'next_source'],
    ['Okay, next one.', 'next_source'],
    ['Next.', 'next_source'],
    ['Move on', 'next_source'],
    ['Skip it.', 'skip_source'],
    ['Skip this one please', 'skip_source'],
    ['Just skip this source, thanks', 'skip_source'],
    ['Stop.', 'stop'],
    ['Please stop', 'stop'],
    ['Stop the research now', 'stop_research'],
    ['Could you stop researching?', 'stop_research'],
    ['Stop talking', 'stop_speaking'],
    ['Never mind.', 'stop_speaking'],
    ['Uh, save this highlight please', 'save_highlight'],
    ['Highlight that', 'save_highlight'],
    ['(clears throat) Next source', 'next_source'],
    ['Can you explain this to me?', 'explain'],
    ['Explain the current source', 'explain'],
    ['What does this mean?', 'explain'],
    ['Explain.', 'explain'],
  ])('matches the tolerant command %s', (transcript, type) => {
    expect(parseVoiceCommand(transcript).type).toBe(type);
  });

  it.each([
    'Next generation battery technology',
    'Next source of renewable energy in Europe?',
    'Skip lists versus balanced trees',
    'Stop codons in molecular biology',
    'Can you stop research funding cuts from passing?',
    'Save the whales campaign history',
    'Highlight the differences between TCP and UDP',
    'Explain quantum computing',
    'Explain this year’s inflation numbers',
    'What does this mean for the economy?',
    'Research shows coffee is healthy, is that true?',
    'Research is expensive, why?',
  ])('keeps the question "%s" as a query', (transcript) => {
    expect(parseVoiceCommand(transcript).type).toBe('query');
  });

  it('accepts polite research requests', () => {
    expect(parseVoiceCommand('Can you research solid state batteries, please?')).toEqual({
      type: 'research',
      query: 'solid state batteries',
    });
  });

  it.each(['(background noise)', '[music]', 'Um.', 'Thank you.', 'Okay.'])(
    'treats noise or filler "%s" as empty',
    (transcript) => {
      expect(parseVoiceCommand(transcript)).toEqual({ type: 'empty' });
    },
  );
});

describe('buildExplainFallback', () => {
  it('uses the active source title and latest highlight', () => {
    expect(buildExplainFallback('Tauri Docs', 'Events are fire and forget.')).toBe(
      "I can't generate an explanation right now. Active source: Tauri Docs. Latest highlight: Events are fire and forget.",
    );
  });

  it('says when there is nothing to explain', () => {
    expect(buildExplainFallback()).toContain('no active source or highlight');
  });

  it('stays short enough to speak', () => {
    const text = buildExplainFallback('t'.repeat(500), 'h'.repeat(2000));
    expect(text.length).toBeLessThan(420);
  });
});
