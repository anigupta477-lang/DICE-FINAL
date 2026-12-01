import { afterEach, describe, expect, it, vi } from 'vitest';
import { AudioRecorder, type AudioRecorderOptions, type MediaRecorderLike } from './audioRecorder';
import { SilenceDetector, type SilenceVerdict } from './silenceDetector';
import { VoiceClient } from './voiceClient';

const STEP_MS = 50;
const SPEECH = 0.12;
const QUIET = 0.003;

/** Feed `[level, durationMs]` segments and report the first verdict and when it happened. */
function run(
  segments: Array<[number | null, number]>,
): { verdict: SilenceVerdict; at: number } | null {
  const detector = new SilenceDetector(0);
  let now = 0;
  for (const [level, duration] of segments) {
    for (let elapsed = 0; elapsed < duration; elapsed += STEP_MS) {
      now += STEP_MS;
      const verdict = detector.sample(level, now);
      if (verdict) return { verdict, at: now };
    }
  }
  return null;
}

describe('SilenceDetector', () => {
  it('ends the recording about one second after speech stops', () => {
    const result = run([[QUIET, 500], [SPEECH, 800], [QUIET, 3000]]);
    expect(result?.verdict).toBe('speech_end');
    expect(result!.at).toBeGreaterThanOrEqual(2300);
    expect(result!.at).toBeLessThanOrEqual(2400);
  });

  it('does not end on a pause shorter than the silence window', () => {
    expect(run([[QUIET, 300], [SPEECH, 500], [QUIET, 700], [SPEECH, 500], [QUIET, 600]])).toBeNull();
  });

  it('detects speech that starts with the first sample', () => {
    expect(run([[SPEECH, 800], [QUIET, 1500]])?.verdict).toBe('speech_end');
  });

  it('adapts to steady background noise', () => {
    expect(run([[0.018, 500], [SPEECH, 800], [0.018, 1500]])?.verdict).toBe('speech_end');
  });

  it('gives up when nobody speaks', () => {
    const result = run([[QUIET, 10000]]);
    expect(result?.verdict).toBe('no_speech');
    expect(result!.at).toBeLessThanOrEqual(6100);
  });

  it('ignores a short click', () => {
    expect(run([[QUIET, 500], [SPEECH, 50], [QUIET, 8000]])?.verdict).toBe('no_speech');
  });

  it('enforces the maximum duration while speech continues', () => {
    expect(run([[QUIET, 200], [SPEECH, 40000]])).toEqual({ verdict: 'max_duration', at: 30000 });
  });

  it.each([null, 0])('only applies the maximum duration when the meter reads %s', (level) => {
    expect(run([[level, 40000]])).toEqual({ verdict: 'max_duration', at: 30000 });
  });
});

describe('AudioRecorder auto-stop', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  function createRecorder(level: () => number, extra: AudioRecorderOptions = {}) {
    const stopTrack = vi.fn();
    const closeMeter = vi.fn();
    const recorder = new AudioRecorder({
      getUserMedia: () => Promise.resolve({ getTracks: () => [{ stop: stopTrack }] }),
      createMediaRecorder: () => {
        const fake = {
          state: 'inactive',
          ondataavailable: null as MediaRecorderLike['ondataavailable'],
          onstop: null as MediaRecorderLike['onstop'],
          onerror: null,
          start() {
            fake.state = 'recording';
            fake.ondataavailable?.({ data: new Blob(['audio']) });
          },
          // Like the browser, report the stop asynchronously.
          stop() {
            fake.state = 'inactive';
            setTimeout(() => fake.onstop?.(), 10);
          },
        };
        return fake;
      },
      isTypeSupported: () => false,
      createLevelMeter: () => ({ read: level, close: closeMeter }),
      ...extra,
    });
    return { recorder, stopTrack, closeMeter };
  }

  it('reports end of speech once and releases the meter and tracks', async () => {
    vi.useFakeTimers();
    let level = SPEECH;
    const { recorder, stopTrack, closeMeter } = createRecorder(() => level);
    const onAutoStop = vi.fn();

    await recorder.start({ onAutoStop });
    await vi.advanceTimersByTimeAsync(600);
    level = QUIET;
    await vi.advanceTimersByTimeAsync(2000);

    expect(onAutoStop.mock.calls).toEqual([['speech_end']]);
    expect(closeMeter).toHaveBeenCalledTimes(1);
    const stopped = recorder.stop();
    await vi.advanceTimersByTimeAsync(20);
    await expect(stopped).resolves.toMatchObject({ mimeType: 'audio/webm' });
    expect(stopTrack).toHaveBeenCalledTimes(1);
  });

  it('stops monitoring and releases tracks on cancel', async () => {
    vi.useFakeTimers();
    const { recorder, stopTrack, closeMeter } = createRecorder(() => QUIET);
    const onAutoStop = vi.fn();

    await recorder.start({ onAutoStop });
    recorder.cancel();
    await vi.advanceTimersByTimeAsync(60000);

    expect(onAutoStop).not.toHaveBeenCalled();
    expect(closeMeter).toHaveBeenCalledTimes(1);
    expect(stopTrack).toHaveBeenCalled();
    expect(vi.getTimerCount()).toBe(0);
  });

  it('keeps a new recording intact while the previous one is still stopping', async () => {
    vi.useFakeTimers();
    const { recorder, stopTrack } = createRecorder(() => QUIET);

    await recorder.start();
    const first = recorder.stop();
    await recorder.start();
    await vi.advanceTimersByTimeAsync(20);

    expect((await first).blob.size).toBeGreaterThan(0);
    expect(stopTrack).toHaveBeenCalledTimes(1);
    expect(recorder.isRecording()).toBe(true);
    recorder.cancel();
  });

  it('times out a microphone that never opens and releases a late stream', async () => {
    vi.useFakeTimers();
    const stopTrack = vi.fn();
    let grant!: () => void;
    const { recorder } = createRecorder(() => QUIET, {
      startTimeoutMs: 1000,
      getUserMedia: () =>
        new Promise((resolve) => {
          grant = () => resolve({ getTracks: () => [{ stop: stopTrack }] });
        }),
    });

    const started = expect(recorder.start()).rejects.toMatchObject({ code: 'MIC_START_TIMEOUT' });
    await vi.advanceTimersByTimeAsync(1000);
    await started;
    grant();
    await vi.advanceTimersByTimeAsync(0);

    expect(stopTrack).toHaveBeenCalledTimes(1);
    expect(recorder.isRecording()).toBe(false);
  });
});

describe('VoiceClient timeouts', () => {
  it('fails with VOICE_TIMEOUT instead of waiting forever', async () => {
    const client = new VoiceClient({
      fetchImpl: () => new Promise<Response>(() => {}),
      timeouts: { transcribeMs: 5, speakMs: 5, explainMs: 5 },
    });

    await expect(client.transcribeAudio(new Blob(['a']))).rejects.toMatchObject({
      code: 'VOICE_TIMEOUT',
    });
    await expect(client.synthesizeSpeech('hi')).rejects.toMatchObject({ code: 'VOICE_TIMEOUT' });
    await expect(client.explain({ prompt: 'x' })).rejects.toMatchObject({ code: 'VOICE_TIMEOUT' });
  });
});
