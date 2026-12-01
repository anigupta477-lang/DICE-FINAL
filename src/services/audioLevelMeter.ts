/**
 * Optional audio level meter. Taps a playing media element with a Web Audio
 * AnalyserNode and publishes a smoothed 0..1 level plus three band values.
 * The rAF loop only runs while attached; everything degrades to a no-op when
 * Web Audio is unavailable or the context cannot be resumed.
 */

export interface AudioLevelSample {
  /** Smoothed overall level, 0..1. */
  level: number;
  /** Smoothed [low, mid, high] band levels, each 0..1. */
  bands: [number, number, number];
}

export type AudioLevelListener = (sample: AudioLevelSample | null) => void;

export interface AnalyserLike {
  fftSize: number;
  frequencyBinCount: number;
  getByteFrequencyData(array: Uint8Array): void;
  connect(destination: unknown): unknown;
  disconnect(): void;
}

export interface MediaSourceLike {
  connect(destination: unknown): unknown;
  disconnect(): void;
}

export interface AudioContextLike {
  state: string;
  destination: unknown;
  resume(): Promise<void>;
  createAnalyser(): AnalyserLike;
  createMediaElementSource(element: unknown): MediaSourceLike;
}

export interface AudioLevelMeterOptions {
  createContext?: () => AudioContextLike | null;
  requestFrame?: (cb: () => void) => number;
  cancelFrame?: (id: number) => void;
  /** Smoothing factors: fast attack, slower release. */
  attack?: number;
  release?: number;
}

const FFT_SIZE = 32;

function defaultCreateContext(): AudioContextLike | null {
  const g = globalThis as unknown as {
    AudioContext?: new () => AudioContextLike;
    webkitAudioContext?: new () => AudioContextLike;
  };
  const Ctor = g.AudioContext ?? g.webkitAudioContext;
  if (!Ctor) return null;
  try {
    return new Ctor();
  } catch {
    return null;
  }
}

function clamp01(v: number): number {
  return v < 0 ? 0 : v > 1 ? 1 : v;
}

export class AudioLevelMeter {
  private readonly createContext: () => AudioContextLike | null;
  private readonly raf: (cb: () => void) => number;
  private readonly caf: (id: number) => void;
  private readonly attack: number;
  private readonly release: number;

  private ctx: AudioContextLike | null = null;
  private ctxFailed = false;
  private readonly listeners = new Set<AudioLevelListener>();

  private token = 0;
  private frameId: number | null = null;
  private source: MediaSourceLike | null = null;
  private analyser: AnalyserLike | null = null;
  private data: Uint8Array | null = null;
  private level = 0;
  private bands: [number, number, number] = [0, 0, 0];

  constructor(options: AudioLevelMeterOptions = {}) {
    this.createContext = options.createContext ?? defaultCreateContext;
    this.raf =
      options.requestFrame ??
      ((cb) =>
        typeof requestAnimationFrame === 'function'
          ? requestAnimationFrame(cb)
          : (setTimeout(cb, 16) as unknown as number));
    this.caf =
      options.cancelFrame ??
      ((id) =>
        typeof cancelAnimationFrame === 'function'
          ? cancelAnimationFrame(id)
          : clearTimeout(id));
    this.attack = options.attack ?? 0.6;
    this.release = options.release ?? 0.15;
  }

  subscribe(listener: AudioLevelListener): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  isRunning(): boolean {
    return this.frameId !== null;
  }

  /**
   * Begin metering a playing element. The element is only routed through Web
   * Audio once the context is running, so a suspended context never mutes it.
   */
  start(element: unknown): void {
    this.stop();
    const token = ++this.token;

    if (!this.ctx && !this.ctxFailed) {
      this.ctx = this.createContext();
      if (!this.ctx) this.ctxFailed = true;
    }
    const ctx = this.ctx;
    if (!ctx) return;

    const wire = () => {
      if (token !== this.token || ctx.state !== 'running') return;
      try {
        const analyser = ctx.createAnalyser();
        analyser.fftSize = FFT_SIZE;
        const source = ctx.createMediaElementSource(element);
        source.connect(analyser);
        analyser.connect(ctx.destination);
        this.source = source;
        this.analyser = analyser;
        this.data = new Uint8Array(analyser.frequencyBinCount);
        this.level = 0;
        this.bands = [0, 0, 0];
        this.frameId = this.raf(this.tick);
      } catch {
        this.teardownGraph();
      }
    };

    if (ctx.state === 'running') {
      wire();
    } else {
      try {
        ctx.resume().then(wire, () => undefined);
      } catch {
        // Leave playback unmetered.
      }
    }
  }

  stop(): void {
    this.token += 1;
    const wasRunning = this.frameId !== null;
    if (this.frameId !== null) {
      this.caf(this.frameId);
      this.frameId = null;
    }
    this.teardownGraph();
    if (wasRunning) this.emit(null);
  }

  private teardownGraph(): void {
    try {
      this.source?.disconnect();
      this.analyser?.disconnect();
    } catch {
      // ignore
    }
    this.source = null;
    this.analyser = null;
    this.data = null;
  }

  private emit(sample: AudioLevelSample | null): void {
    this.listeners.forEach((l) => l(sample));
  }

  private readonly tick = (): void => {
    const analyser = this.analyser;
    const data = this.data;
    if (!analyser || !data) {
      this.frameId = null;
      return;
    }
    analyser.getByteFrequencyData(data);
    const n = data.length;
    const third = Math.max(1, Math.floor(n / 3));
    const avg = (from: number, to: number) => {
      let sum = 0;
      let count = 0;
      for (let i = from; i < Math.min(to, n); i += 1) {
        sum += data[i] ?? 0;
        count += 1;
      }
      return count === 0 ? 0 : sum / count / 255;
    };
    const raw: [number, number, number] = [
      avg(0, third),
      avg(third, third * 2),
      avg(third * 2, n),
    ];
    const rawLevel = avg(0, n);

    const smooth = (prev: number, next: number) =>
      prev + (next - prev) * (next > prev ? this.attack : this.release);
    this.level = clamp01(smooth(this.level, rawLevel));
    this.bands = [
      clamp01(smooth(this.bands[0], raw[0])),
      clamp01(smooth(this.bands[1], raw[1])),
      clamp01(smooth(this.bands[2], raw[2])),
    ];
    this.emit({ level: this.level, bands: [this.bands[0], this.bands[1], this.bands[2]] });
    this.frameId = this.raf(this.tick);
  };
}
