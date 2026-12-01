import { AudioLevelMeter, type AudioLevelListener } from './audioLevelMeter';

export interface AudioElementLike {
  src: string;
  onended: (() => void) | null;
  onerror: (() => void) | null;
  play(): Promise<void>;
  pause(): void;
  currentTime: number;
}

export interface VoiceAudioPlayerOptions {
  createAudio?: (url: string) => AudioElementLike;
  createObjectURL?: (blob: Blob) => string;
  revokeObjectURL?: (url: string) => void;
  /** Optional level meter; defaults to a Web Audio based one, null disables. */
  levelMeter?: AudioLevelMeter | null;
}

export interface PlaybackResult {
  completed: boolean;
  stopped: boolean;
  error: string | null;
}

/**
 * Single-stream desktop audio player. Stops any current playback before starting new audio.
 */
export class VoiceAudioPlayer {
  private readonly createAudioFn: (url: string) => AudioElementLike;
  private readonly createObjectURLFn: (blob: Blob) => string;
  private readonly revokeObjectURLFn: (url: string) => void;

  private readonly levelMeter: AudioLevelMeter | null;

  private activeAudio: AudioElementLike | null = null;
  private activeUrl: string | null = null;
  private activeResolve: ((result: PlaybackResult) => void) | null = null;

  constructor(options: VoiceAudioPlayerOptions = {}) {
    this.levelMeter =
      options.levelMeter === undefined ? new AudioLevelMeter() : options.levelMeter;
    this.createAudioFn =
      options.createAudio ?? ((url) => new Audio(url) as unknown as AudioElementLike);
    this.createObjectURLFn =
      options.createObjectURL ?? ((blob) => URL.createObjectURL(blob));
    this.revokeObjectURLFn =
      options.revokeObjectURL ?? ((url) => URL.revokeObjectURL(url));
  }

  /** Subscribe to smoothed playback levels; receives null when metering ends. */
  subscribeLevel(listener: AudioLevelListener): () => void {
    return this.levelMeter ? this.levelMeter.subscribe(listener) : () => undefined;
  }

  isPlaying(): boolean {
    return this.activeAudio !== null;
  }

  async playBlob(blob: Blob): Promise<PlaybackResult> {
    this.stop();

    if (!blob || blob.size === 0) {
      return { completed: false, stopped: false, error: 'Audio stream was empty.' };
    }

    const url = this.createObjectURLFn(blob);
    const audio = this.createAudioFn(url);
    this.activeUrl = url;
    this.activeAudio = audio;

    return new Promise<PlaybackResult>((resolve) => {
      let settled = false;
      const finalize = (result: PlaybackResult) => {
        if (settled) return;
        settled = true;
        if (this.activeAudio === audio) {
          this.activeAudio = null;
        }
        if (this.activeResolve === finalizeResolve) {
          this.activeResolve = null;
        }
        audio.onended = null;
        audio.onerror = null;
        this.levelMeter?.stop();
        if (this.activeUrl === url) {
          this.activeUrl = null;
        }
        try {
          this.revokeObjectURLFn(url);
        } catch {
          // Ignore URL cleanup errors.
        }
        resolve(result);
      };

      const finalizeResolve = (result: PlaybackResult) => finalize(result);
      this.activeResolve = finalizeResolve;

      audio.onended = () => {
        finalize({ completed: true, stopped: false, error: null });
      };

      audio.onerror = () => {
        finalize({ completed: false, stopped: false, error: 'Audio playback failed.' });
      };

      try {
        this.levelMeter?.start(audio);
        const playPromise = audio.play();
        if (playPromise && typeof playPromise.catch === 'function') {
          playPromise.catch((err) => {
            finalize({
              completed: false,
              stopped: false,
              error: err instanceof Error ? err.message : 'Audio playback was blocked.',
            });
          });
        }
      } catch (err) {
        finalize({
          completed: false,
          stopped: false,
          error: err instanceof Error ? err.message : 'Audio playback failed.',
        });
      }
    });
  }

  stop(): void {
    const audio = this.activeAudio;
    const resolve = this.activeResolve;
    this.activeAudio = null;
    this.activeResolve = null;

    this.levelMeter?.stop();

    if (audio) {
      audio.onended = null;
      audio.onerror = null;
      try {
        audio.pause();
        audio.currentTime = 0;
      } catch {
        // Ignore pause errors on disposed elements.
      }
    }

    if (this.activeUrl) {
      const url = this.activeUrl;
      this.activeUrl = null;
      try {
        this.revokeObjectURLFn(url);
      } catch {
        // Ignore cleanup errors.
      }
    }

    if (resolve) {
      resolve({ completed: false, stopped: true, error: null });
    }
  }
}
