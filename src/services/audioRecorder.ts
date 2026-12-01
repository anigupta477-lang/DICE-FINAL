import {
  createWebAudioLevelMeter,
  SilenceDetector,
  type LevelMeter,
  type SilenceDetectorOptions,
  type SilenceVerdict,
} from './silenceDetector';

export class AudioRecorderError extends Error {
  public readonly code: string;

  constructor(code: string, message: string) {
    super(message);
    this.name = 'AudioRecorderError';
    this.code = code;
  }
}

export interface MediaTrackLike {
  stop(): void;
  enabled?: boolean;
  readyState?: string;
}

export interface MediaStreamLike {
  getTracks(): MediaTrackLike[];
}

export interface MediaRecorderLike {
  readonly state: string;
  readonly mimeType?: string;
  ondataavailable: ((event: { data: Blob }) => void) | null;
  onstop: (() => void) | null;
  onerror: ((event: unknown) => void) | null;
  start(timeslice?: number): void;
  stop(): void;
}

export interface AudioRecorderOptions {
  getUserMedia?: (constraints: MediaStreamConstraints) => Promise<MediaStreamLike>;
  createMediaRecorder?: (stream: MediaStreamLike, mimeType?: string) => MediaRecorderLike;
  isTypeSupported?: (mimeType: string) => boolean;
  keepWarmMs?: number;
  createLevelMeter?: (stream: MediaStreamLike) => LevelMeter | null;
  silence?: Partial<SilenceDetectorOptions>;
  /** How long to wait for the microphone (including a permission prompt) to open. */
  startTimeoutMs?: number;
}

export type AutoStopReason = SilenceVerdict | 'recorder_stopped';

export interface RecorderStartOptions {
  /** Called once when the recording should end on its own. The caller then calls stop(). */
  onAutoStop?: (reason: AutoStopReason) => void;
}

export interface RecordedAudio {
  blob: Blob;
  mimeType: string;
}

const LEVEL_POLL_MS = 50;
const DEFAULT_START_TIMEOUT_MS = 20000;
const STOP_TIMEOUT_MS = 3000;

const PREFERRED_MIME_TYPES = [
  'audio/webm;codecs=opus',
  'audio/webm',
  'audio/ogg;codecs=opus',
  'audio/mp4',
];

function defaultIsTypeSupported(mimeType: string): boolean {
  if (typeof MediaRecorder === 'undefined' || typeof MediaRecorder.isTypeSupported !== 'function') {
    return false;
  }
  return MediaRecorder.isTypeSupported(mimeType);
}

function stopTracks(stream: MediaStreamLike | null): void {
  stream?.getTracks().forEach((track) => track.stop());
}

function toAccessError(err: unknown): AudioRecorderError {
  if (err instanceof AudioRecorderError) {
    return err;
  }
  const name = err instanceof Error ? err.name : '';
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
    return new AudioRecorderError(
      'MIC_PERMISSION_DENIED',
      'Microphone access is blocked. Enable it for DICE in System Settings > Privacy & Security > Microphone, then try again.',
    );
  }
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
    return new AudioRecorderError('MIC_NOT_FOUND', 'No microphone device was found.');
  }
  return new AudioRecorderError(
    'MIC_ACCESS_FAILED',
    err instanceof Error ? err.message : 'Failed to access microphone.',
  );
}

/**
 * Ephemeral in-memory microphone recorder. Never persists audio to disk.
 */
export class AudioRecorder {
  private readonly getUserMediaFn: (constraints: MediaStreamConstraints) => Promise<MediaStreamLike>;
  private readonly createMediaRecorderFn: (
    stream: MediaStreamLike,
    mimeType?: string,
  ) => MediaRecorderLike;
  private readonly isTypeSupportedFn: (mimeType: string) => boolean;
  private readonly keepWarmMs: number;
  private readonly createLevelMeterFn: (stream: MediaStreamLike) => LevelMeter | null;
  private readonly silenceOptions: Partial<SilenceDetectorOptions>;
  private readonly startTimeoutMs: number;

  private generation = 0;
  private pendingStart: Promise<void> | null = null;
  private stopMonitor: (() => void) | null = null;
  private stream: MediaStreamLike | null = null;
  private recorder: MediaRecorderLike | null = null;
  private chunks: Blob[] = [];
  private activeMimeType = 'audio/webm';
  private warmTimer: ReturnType<typeof setTimeout> | null = null;
  private streamPromise: Promise<MediaStreamLike> | null = null;

  constructor(options: AudioRecorderOptions = {}) {
    this.keepWarmMs = options.keepWarmMs ?? 0;
    this.getUserMediaFn =
      options.getUserMedia ??
      ((constraints) => {
        if (
          typeof navigator === 'undefined' ||
          !navigator.mediaDevices ||
          typeof navigator.mediaDevices.getUserMedia !== 'function'
        ) {
          return Promise.reject(
            new AudioRecorderError('MIC_UNAVAILABLE', 'Microphone API is unavailable in this environment.'),
          );
        }
        return navigator.mediaDevices.getUserMedia(constraints);
      });

    this.createMediaRecorderFn =
      options.createMediaRecorder ??
      ((stream, mimeType) => {
        if (typeof MediaRecorder === 'undefined') {
          throw new AudioRecorderError('RECORDER_UNAVAILABLE', 'MediaRecorder is unavailable.');
        }
        return (mimeType
          ? new MediaRecorder(stream as MediaStream, { mimeType })
          : new MediaRecorder(stream as MediaStream)) as unknown as MediaRecorderLike;
      });

    this.isTypeSupportedFn = options.isTypeSupported ?? defaultIsTypeSupported;
    this.createLevelMeterFn = options.createLevelMeter ?? createWebAudioLevelMeter;
    this.silenceOptions = options.silence ?? {};
    this.startTimeoutMs = options.startTimeoutMs ?? DEFAULT_START_TIMEOUT_MS;
  }

  isRecording(): boolean {
    return this.recorder !== null && this.recorder.state === 'recording';
  }

  private hasLiveStream(): boolean {
    if (!this.stream) return false;
    const tracks = this.stream.getTracks();
    return tracks.length > 0 && tracks.every((t) => t.readyState !== 'ended');
  }

  private clearWarmTimer(): void {
    if (this.warmTimer !== null) {
      clearTimeout(this.warmTimer);
      this.warmTimer = null;
    }
  }

  private scheduleWarmRelease(): void {
    this.clearWarmTimer();
    if (this.keepWarmMs <= 0) {
      this.releaseStream();
      return;
    }
    if (this.stream) {
      this.stream.getTracks().forEach((track) => {
        track.enabled = false;
      });
    }
    this.warmTimer = setTimeout(() => {
      this.warmTimer = null;
      if (!this.isRecording()) {
        this.releaseStream();
      }
    }, this.keepWarmMs);
  }

  private async acquireStream(): Promise<MediaStreamLike> {
    this.clearWarmTimer();
    if (this.hasLiveStream() && this.stream) {
      this.stream.getTracks().forEach((track) => {
        track.enabled = true;
      });
      return this.stream;
    }

    if (this.streamPromise) {
      const existing = await this.streamPromise;
      existing.getTracks().forEach((track) => {
        track.enabled = true;
      });
      return existing;
    }

    const promise = (async () => {
      this.releaseStream();
      try {
        const stream = await this.requestStream();
        this.stream = stream;
        return stream;
      } finally {
        this.streamPromise = null;
      }
    })();

    this.streamPromise = promise;
    return promise;
  }

  /**
   * Best-effort pre-warm of the microphone stream so push-to-talk starts without cold-start delay.
   */
  async warmUp(): Promise<void> {
    if (this.keepWarmMs <= 0 || this.isRecording() || this.hasLiveStream()) {
      return;
    }
    try {
      await this.acquireStream();
      if (!this.isRecording()) {
        this.scheduleWarmRelease();
      }
    } catch {
      // Ignore pre-warm failures (e.g., permission not yet granted or no mic device).
    }
  }

  /** Open the microphone and record. Resolves without recording if cancel() ran meanwhile. */
  start(options: RecorderStartOptions = {}): Promise<void> {
    if (this.isRecording()) {
      return Promise.resolve();
    }
    if (this.pendingStart) {
      return this.pendingStart;
    }

    this.clearMonitor();
    this.recorder = null;
    this.chunks = [];
    const pending = this.open(++this.generation, options).finally(() => {
      if (this.pendingStart === pending) {
        this.pendingStart = null;
      }
    });
    this.pendingStart = pending;
    return pending;
  }

  async stop(): Promise<RecordedAudio> {
    const recorder = this.recorder;
    if (!recorder) {
      this.cancel();
      throw new AudioRecorderError('NOT_RECORDING', 'No active microphone recording.');
    }

    // Detach this recording so a new one can start while this one is still flushing.
    const stream = this.stream;
    const chunks = this.chunks;
    const fallbackMimeType = this.activeMimeType;
    this.clearMonitor();
    if (this.keepWarmMs <= 0) {
      this.stream = null;
    }
    this.recorder = null;
    this.chunks = [];

    return new Promise<RecordedAudio>((resolve, reject) => {
      let settled = false;
      let timer: ReturnType<typeof setTimeout> | undefined;
      const settle = (error?: AudioRecorderError) => {
        if (settled) return;
        settled = true;
        clearTimeout(timer);
        if (this.keepWarmMs > 0 && stream && this.stream === stream) {
          this.scheduleWarmRelease();
        } else {
          stopTracks(stream);
        }
        const mimeType = (recorder.mimeType || fallbackMimeType).split(';')[0];
        const blob = new Blob(chunks, { type: mimeType });
        if (error) {
          reject(error);
        } else if (blob.size === 0) {
          reject(new AudioRecorderError('EMPTY_AUDIO', 'No audio was captured.'));
        } else {
          resolve({ blob, mimeType });
        }
      };

      if (recorder.state !== 'recording') {
        settle();
        return;
      }

      recorder.onstop = () => settle();
      recorder.onerror = () =>
        settle(new AudioRecorderError('RECORDER_FAILED', 'Microphone recording failed.'));
      timer = setTimeout(() => settle(), STOP_TIMEOUT_MS);

      try {
        recorder.stop();
      } catch (err) {
        settle(
          new AudioRecorderError(
            'RECORDER_FAILED',
            err instanceof Error ? err.message : 'Failed to stop recording.',
          ),
        );
      }
    });
  }

  cancel(): void {
    this.clearMonitor();
    this.clearWarmTimer();
    this.generation += 1;
    this.pendingStart = null;
    const recorder = this.recorder;
    if (recorder) {
      recorder.ondataavailable = null;
      recorder.onstop = null;
      recorder.onerror = null;
      if (recorder.state === 'recording') {
        try {
          recorder.stop();
        } catch {
          // Ignore stop errors during cancel.
        }
      }
    }
    this.recorder = null;
    this.chunks = [];
    this.releaseStream();
  }

  dispose(): void {
    this.cancel();
  }

  private releaseStream(): void {
    this.clearWarmTimer();
    stopTracks(this.stream);
    this.stream = null;
  }

  private async open(generation: number, options: RecorderStartOptions): Promise<void> {
    let stream: MediaStreamLike;
    try {
      stream = await this.acquireStream();
    } catch (err) {
      if (generation !== this.generation) return;
      throw toAccessError(err);
    }

    if (generation !== this.generation) {
      stopTracks(stream);
      return;
    }

    const selectedMime = PREFERRED_MIME_TYPES.find((type) => this.isTypeSupportedFn(type));
    try {
      const recorder = this.createMediaRecorderFn(stream, selectedMime);
      const chunks: Blob[] = [];
      this.stream = stream;
      this.recorder = recorder;
      this.chunks = chunks;
      this.activeMimeType = (recorder.mimeType || selectedMime || 'audio/webm').split(';')[0];

      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
          chunks.push(event.data);
        }
      };

      recorder.start(100);
      if (options.onAutoStop) {
        this.startMonitor(stream, recorder, options.onAutoStop);
      }
    } catch (err) {
      stopTracks(stream);
      this.stream = null;
      this.cleanup();
      if (err instanceof AudioRecorderError) {
        throw err;
      }
      throw new AudioRecorderError(
        'RECORDER_FAILED',
        err instanceof Error ? err.message : 'Failed to start microphone recording.',
      );
    }
  }

  /** getUserMedia with a deadline. A stream that arrives too late is released immediately. */
  private requestStream(): Promise<MediaStreamLike> {
    return new Promise((resolve, reject) => {
      let timedOut = false;
      const timer = setTimeout(() => {
        timedOut = true;
        reject(
          new AudioRecorderError(
            'MIC_START_TIMEOUT',
            'The microphone did not start. If macOS asked for permission, allow it and try again.',
          ),
        );
      }, this.startTimeoutMs);

      this.getUserMediaFn({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      }).then(
        (stream) => {
          clearTimeout(timer);
          if (timedOut) stopTracks(stream);
          else resolve(stream);
        },
        (err) => {
          clearTimeout(timer);
          reject(err);
        },
      );
    });
  }

  private startMonitor(
    stream: MediaStreamLike,
    recorder: MediaRecorderLike,
    onAutoStop: (reason: AutoStopReason) => void,
  ): void {
    let meter: LevelMeter | null = null;
    try {
      meter = this.createLevelMeterFn(stream);
    } catch {
      // Without a meter the hard maximum duration and manual stop still apply.
    }

    const detector = new SilenceDetector(Date.now(), this.silenceOptions);
    const timer = setInterval(() => {
      const reason =
        recorder.state !== 'recording'
          ? 'recorder_stopped'
          : detector.sample(meter ? meter.read() : null, Date.now());
      if (!reason) return;
      this.clearMonitor();
      onAutoStop(reason);
    }, LEVEL_POLL_MS);

    this.stopMonitor = () => {
      clearInterval(timer);
      meter?.close();
    };
  }

  private clearMonitor(): void {
    this.stopMonitor?.();
    this.stopMonitor = null;
  }

  private cleanup(): void {
    this.clearMonitor();
    this.recorder = null;
    this.chunks = [];
    if (this.keepWarmMs > 0 && this.hasLiveStream()) {
      this.scheduleWarmRelease();
    } else {
      this.releaseStream();
    }
  }
}
