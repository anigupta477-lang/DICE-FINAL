import { describe, expect, it, vi } from 'vitest';
import { VoiceAudioPlayer, type AudioElementLike } from './audioPlayer';
import {
  AudioRecorder,
  AudioRecorderError,
  type MediaRecorderLike,
  type MediaStreamLike,
} from './audioRecorder';
import { VoiceClient, VoiceClientError } from './voiceClient';

describe('AudioRecorder', () => {
  it('throws MIC_PERMISSION_DENIED when user denies microphone access', async () => {
    const deniedErr = new Error('Permission denied');
    deniedErr.name = 'NotAllowedError';

    const recorder = new AudioRecorder({
      getUserMedia: () => Promise.reject(deniedErr),
    });

    await expect(recorder.start()).rejects.toMatchObject({
      code: 'MIC_PERMISSION_DENIED',
    });
    expect(recorder.isRecording()).toBe(false);
  });

  it('captures audio in memory and stops all tracks on stop()', async () => {
    const stopTrack = vi.fn();
    const stream: MediaStreamLike = {
      getTracks: () => [{ stop: stopTrack }],
    };

    const fakeRecorder: MediaRecorderLike = {
      state: 'inactive',
      mimeType: 'audio/webm',
      ondataavailable: null,
      onstop: null,
      onerror: null,
      start() {
        (this as { state: string }).state = 'recording';
        this.ondataavailable?.({ data: new Blob(['audio-chunk'], { type: 'audio/webm' }) });
      },
      stop() {
        (this as { state: string }).state = 'inactive';
        this.onstop?.();
      },
    };

    const recorder = new AudioRecorder({
      getUserMedia: () => Promise.resolve(stream),
      createMediaRecorder: () => fakeRecorder,
      isTypeSupported: (mime) => mime === 'audio/webm',
    });

    await recorder.start();
    expect(recorder.isRecording()).toBe(true);

    const recorded = await recorder.stop();
    expect(recorded.mimeType).toBe('audio/webm');
    expect(recorded.blob.size).toBeGreaterThan(0);
    expect(stopTrack).toHaveBeenCalledTimes(1);
    expect(recorder.isRecording()).toBe(false);
  });

  it('throws AudioRecorderError when stop() is called without active recording', async () => {
    const recorder = new AudioRecorder();
    await expect(recorder.stop()).rejects.toBeInstanceOf(AudioRecorderError);
  });

  it('reuses a warm stream across consecutive recordings and stops tracks on dispose()', async () => {
    const track = { enabled: true, readyState: 'live', stop: vi.fn() };
    const getUserMedia = vi.fn(async () => ({
      getTracks: () => [track],
    }));

    const recorder = new AudioRecorder({
      keepWarmMs: 5000,
      getUserMedia,
      isTypeSupported: (mime) => mime === 'audio/webm',
      createMediaRecorder: (): MediaRecorderLike => ({
        state: 'inactive',
        mimeType: 'audio/webm',
        ondataavailable: null,
        onstop: null,
        onerror: null,
        start() {
          (this as { state: string }).state = 'recording';
          this.ondataavailable?.({ data: new Blob(['chunk'], { type: 'audio/webm' }) });
        },
        stop() {
          (this as { state: string }).state = 'inactive';
          this.onstop?.();
        },
      }),
    });

    await recorder.warmUp();
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(track.enabled).toBe(false);
    expect(track.stop).not.toHaveBeenCalled();

    await recorder.start();
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    expect(track.enabled).toBe(true);
    await recorder.stop();
    expect(track.enabled).toBe(false);
    expect(track.stop).not.toHaveBeenCalled();

    await recorder.start();
    expect(getUserMedia).toHaveBeenCalledTimes(1);
    await recorder.stop();

    recorder.dispose();
    expect(track.stop).toHaveBeenCalledTimes(1);
  });
});

describe('VoiceAudioPlayer', () => {
  it('plays audio and revokes object URL on completion', async () => {
    const createdElements: AudioElementLike[] = [];
    const revokedUrls: string[] = [];

    const player = new VoiceAudioPlayer({
      createObjectURL: () => 'blob:audio-1',
      revokeObjectURL: (url) => revokedUrls.push(url),
      createAudio: (url) => {
        const el: AudioElementLike = {
          src: url,
          onended: null,
          onerror: null,
          currentTime: 0,
          play: () => Promise.resolve(),
          pause: vi.fn(),
        };
        createdElements.push(el);
        return el;
      },
    });

    const playPromise = player.playBlob(new Blob(['mp3-bytes'], { type: 'audio/mpeg' }));
    expect(player.isPlaying()).toBe(true);
    createdElements[0].onended?.();

    const result = await playPromise;
    expect(result).toEqual({ completed: true, stopped: false, error: null });
    expect(player.isPlaying()).toBe(false);
    expect(revokedUrls).toEqual(['blob:audio-1']);
  });

  it('stops current playback immediately when a new response begins', async () => {
    const createdElements: AudioElementLike[] = [];
    let counter = 0;

    const player = new VoiceAudioPlayer({
      createObjectURL: () => `blob:audio-${++counter}`,
      revokeObjectURL: vi.fn(),
      createAudio: (url) => {
        const el: AudioElementLike = {
          src: url,
          onended: null,
          onerror: null,
          currentTime: 0,
          play: () => Promise.resolve(),
          pause: vi.fn(),
        };
        createdElements.push(el);
        return el;
      },
    });

    const firstPromise = player.playBlob(new Blob(['first'], { type: 'audio/mpeg' }));
    const secondPromise = player.playBlob(new Blob(['second'], { type: 'audio/mpeg' }));

    const firstResult = await firstPromise;
    expect(firstResult).toEqual({ completed: false, stopped: true, error: null });
    expect(createdElements[0].pause).toHaveBeenCalledTimes(1);

    createdElements[1].onended?.();
    const secondResult = await secondPromise;
    expect(secondResult).toEqual({ completed: true, stopped: false, error: null });
  });

  it('handles playback errors gracefully without throwing', async () => {
    const player = new VoiceAudioPlayer({
      createObjectURL: () => 'blob:audio-err',
      revokeObjectURL: vi.fn(),
      createAudio: (url) => ({
        src: url,
        onended: null,
        onerror: null,
        currentTime: 0,
        play: () => Promise.reject(new Error('Audio device busy')),
        pause: vi.fn(),
      }),
    });

    const result = await player.playBlob(new Blob(['mp3'], { type: 'audio/mpeg' }));
    expect(result).toEqual({
      completed: false,
      stopped: false,
      error: 'Audio device busy',
    });
    expect(player.isPlaying()).toBe(false);
  });
});

describe('VoiceClient', () => {
  it('posts audio to /api/voice/transcribe and surfaces VOICE_NOT_CONFIGURED errors', async () => {
    const fetchOk = vi.fn(async () =>
      new Response(JSON.stringify({ text: 'Next source', model: 'scribe_v3' }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      }),
    );

    const client = new VoiceClient({ baseUrl: 'http://127.0.0.1:8000', fetchImpl: fetchOk });
    const res = await client.transcribeAudio(new Blob(['bytes'], { type: 'audio/webm' }), 'audio/webm');
    expect(res).toEqual({ text: 'Next source', model: 'scribe_v3' });
    expect(fetchOk).toHaveBeenCalledTimes(1);

    const fetchMissing = vi.fn(async () =>
      new Response(
        JSON.stringify({
          code: 'VOICE_NOT_CONFIGURED',
          message: 'ElevenLabs API key is not configured.',
        }),
        { status: 503, headers: { 'Content-Type': 'application/json' } },
      ),
    );
    const unconfiguredClient = new VoiceClient({
      baseUrl: 'http://127.0.0.1:8000',
      fetchImpl: fetchMissing,
    });
    await expect(
      unconfiguredClient.synthesizeSpeech('Hello'),
    ).rejects.toMatchObject({
      code: 'VOICE_NOT_CONFIGURED',
      status: 503,
    });
    await expect(
      unconfiguredClient.synthesizeSpeech('Hello'),
    ).rejects.toBeInstanceOf(VoiceClientError);
  });
});
