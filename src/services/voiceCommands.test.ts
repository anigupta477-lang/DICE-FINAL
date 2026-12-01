import { describe, expect, it } from 'vitest';
import { parseVoiceCommand } from './voiceCommands';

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
});
