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
}

export interface RecordedAudio {
  blob: Blob;
  mimeType: string;
}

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
        const stream = await this.getUserMediaFn({
          audio: {
            echoCancellation: false,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
        this.stream = stream;
        return stream;
      } catch (err) {
        if (err instanceof AudioRecorderError) {
          throw err;
        }
        const name = err instanceof Error ? err.name : '';
        if (name === 'NotAllowedError' || name === 'PermissionDeniedError') {
          throw new AudioRecorderError(
            'MIC_PERMISSION_DENIED',
            'Microphone permission was denied. Allow microphone access and try again.',
          );
        }
        if (name === 'NotFoundError' || name === 'DevicesNotFoundError') {
          throw new AudioRecorderError('MIC_NOT_FOUND', 'No microphone device was found.');
        }
        throw new AudioRecorderError(
          'MIC_ACCESS_FAILED',
          err instanceof Error ? err.message : 'Failed to access microphone.',
        );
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

  async start(): Promise<void> {
    if (this.isRecording()) {
      return;
    }

    this.chunks = [];
    const stream = await this.acquireStream();

    const selectedMime = PREFERRED_MIME_TYPES.find((type) => this.isTypeSupportedFn(type));
    try {
      const recorder = this.createMediaRecorderFn(stream, selectedMime);
      this.stream = stream;
      this.recorder = recorder;
      this.activeMimeType = (recorder.mimeType || selectedMime || 'audio/webm').split(';')[0];

      recorder.ondataavailable = (event) => {
        if (event.data && event.data.size > 0) {
          this.chunks.push(event.data);
        }
      };

      recorder.start(50);
    } catch (err) {
      this.releaseStream();
      this.recorder = null;
      if (err instanceof AudioRecorderError) {
        throw err;
      }
      throw new AudioRecorderError(
        'RECORDER_FAILED',
        err instanceof Error ? err.message : 'Failed to start microphone recording.',
      );
    }
  }

  async stop(): Promise<RecordedAudio> {
    const recorder = this.recorder;
    if (!recorder) {
      this.releaseStream();
      throw new AudioRecorderError('NOT_RECORDING', 'No active microphone recording.');
    }

    if (recorder.state !== 'recording') {
      const mimeType = this.activeMimeType;
      const blob = new Blob(this.chunks, { type: mimeType });
      this.cleanup();
      return { blob, mimeType };
    }

    return new Promise<RecordedAudio>((resolve, reject) => {
      let settled = false;
      const finish = () => {
        if (settled) return;
        settled = true;
        const mimeType = (recorder.mimeType || this.activeMimeType || 'audio/webm').split(';')[0];
        const blob = new Blob(this.chunks, { type: mimeType });
        this.cleanup();
        if (blob.size === 0) {
          reject(new AudioRecorderError('EMPTY_AUDIO', 'No audio was captured.'));
          return;
        }
        resolve({ blob, mimeType });
      };

      recorder.onstop = finish;
      recorder.onerror = () => {
        if (settled) return;
        settled = true;
        this.cleanup();
        reject(new AudioRecorderError('RECORDER_FAILED', 'Microphone recording failed.'));
      };

      try {
        recorder.stop();
      } catch (err) {
        settled = true;
        this.cleanup();
        reject(
          new AudioRecorderError(
            'RECORDER_FAILED',
            err instanceof Error ? err.message : 'Failed to stop recording.',
          ),
        );
      }
    });
  }

  cancel(): void {
    this.clearWarmTimer();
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
    if (this.stream) {
      this.stream.getTracks().forEach((track) => track.stop());
      this.stream = null;
    }
  }

  private cleanup(): void {
    this.recorder = null;
    this.chunks = [];
    if (this.keepWarmMs > 0 && this.hasLiveStream()) {
      this.scheduleWarmRelease();
    } else {
      this.releaseStream();
    }
  }
}
