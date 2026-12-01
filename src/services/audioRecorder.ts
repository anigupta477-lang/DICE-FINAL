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

  private stream: MediaStreamLike | null = null;
  private recorder: MediaRecorderLike | null = null;
  private chunks: Blob[] = [];
  private activeMimeType = 'audio/webm';

  constructor(options: AudioRecorderOptions = {}) {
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

  async start(): Promise<void> {
    if (this.isRecording()) {
      return;
    }

    this.releaseStream();
    this.chunks = [];

    let stream: MediaStreamLike;
    try {
      stream = await this.getUserMediaFn({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
        },
      });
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
    }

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

      recorder.start(100);
    } catch (err) {
      stream.getTracks().forEach((track) => track.stop());
      this.stream = null;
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
    this.cleanup();
  }

  private releaseStream(): void {
    if (this.stream) {
      this.stream.getTracks().forEach((track) => track.stop());
      this.stream = null;
    }
  }

  private cleanup(): void {
    this.releaseStream();
    this.recorder = null;
    this.chunks = [];
  }
}
