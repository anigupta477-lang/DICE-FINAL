/**
 * End-of-speech detection from microphone audio levels (RMS, 0..1).
 */
export interface SilenceDetectorOptions {
  /** Quiet time after speech that ends the recording. */
  silenceMs: number;
  /** Give up when no speech was heard for this long. */
  noSpeechMs: number;
  /** Hard cap on a recording, applied even when no level meter works. */
  maxMs: number;
  /** Continuous voiced time needed to count as speech (rejects clicks). */
  minSpeechMs: number;
  /** Bounds for the adaptive speech threshold. */
  minThreshold: number;
  maxThreshold: number;
}

export const DEFAULT_SILENCE_OPTIONS: SilenceDetectorOptions = {
  silenceMs: 1000,
  noSpeechMs: 6000,
  maxMs: 30000,
  minSpeechMs: 150,
  minThreshold: 0.012,
  maxThreshold: 0.06,
};

export type SilenceVerdict = 'speech_end' | 'no_speech' | 'max_duration';

export class SilenceDetector {
  private readonly options: SilenceDetectorOptions;
  private readonly startedAt: number;
  private lastAt: number;
  private meterStartedAt: number | null = null;
  private noiseFloor = Number.POSITIVE_INFINITY;
  private peak = 0;
  private voicedMs = 0;
  private heardSpeech = false;
  private silentSince: number | null = null;

  constructor(startedAt: number, options: Partial<SilenceDetectorOptions> = {}) {
    this.options = { ...DEFAULT_SILENCE_OPTIONS, ...options };
    this.startedAt = startedAt;
    this.lastAt = startedAt;
  }

  /**
   * Feed one level reading. `null` means the meter is unavailable. A meter that has only ever
   * reported exact zero is treated the same way, so a broken meter never discards a recording.
   */
  sample(level: number | null, now: number): SilenceVerdict | null {
    const { silenceMs, noSpeechMs, maxMs, minSpeechMs, minThreshold, maxThreshold } = this.options;
    const elapsed = now - this.lastAt;
    this.lastAt = now;

    if (now - this.startedAt >= maxMs) return 'max_duration';
    if (level === null || !Number.isFinite(level)) return null;
    if (this.meterStartedAt === null) {
      if (level <= 0) return null;
      this.meterStartedAt = now;
    }

    if (level > 0) this.noiseFloor = Math.min(this.noiseFloor, level);
    const threshold = Math.min(maxThreshold, Math.max(minThreshold, this.noiseFloor * 3));
    const voiced = this.heardSpeech
      ? level >= Math.max(threshold * 0.7, Math.min(maxThreshold, this.peak * 0.1))
      : level >= threshold;

    if (voiced) {
      this.silentSince = null;
      this.peak = Math.max(this.peak, level);
      this.voicedMs += elapsed;
      if (this.voicedMs >= minSpeechMs) this.heardSpeech = true;
      return null;
    }

    if (!this.heardSpeech) {
      this.voicedMs = 0;
      return now - this.meterStartedAt >= noSpeechMs ? 'no_speech' : null;
    }

    this.silentSince ??= now;
    return now - this.silentSince >= silenceMs ? 'speech_end' : null;
  }
}

export interface LevelMeter {
  /** Current RMS level, or `null` while no reading is available. */
  read(): number | null;
  close(): void;
}

/** Web Audio level meter for a microphone stream. Returns `null` where Web Audio is missing. */
export function createWebAudioLevelMeter(stream: unknown): LevelMeter | null {
  if (typeof AudioContext === 'undefined') {
    return null;
  }

  const context = new AudioContext();
  const close = () => void context.close().catch(() => {});
  const resume = () => void context.resume().catch(() => {});

  try {
    const analyser = context.createAnalyser();
    analyser.fftSize = 2048;
    context.createMediaStreamSource(stream as MediaStream).connect(analyser);
    const samples = new Float32Array(analyser.fftSize);
    resume();

    return {
      read() {
        if (context.state !== 'running') {
          resume();
          return null;
        }
        analyser.getFloatTimeDomainData(samples);
        let sum = 0;
        for (const value of samples) sum += value * value;
        return Math.sqrt(sum / samples.length);
      },
      close,
    };
  } catch {
    close();
    return null;
  }
}
