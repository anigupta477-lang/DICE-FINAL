import { describe, expect, it, vi } from 'vitest';
import { AudioLevelMeter } from './audioLevelMeter';
import { VoiceAudioPlayer, type AudioElementLike } from './audioPlayer';

function setup() {
  const els: AudioElementLike[] = [];
  const meter = new AudioLevelMeter({ createContext: () => null });
  const start = vi.spyOn(meter, 'start');
  const stop = vi.spyOn(meter, 'stop');
  const player = new VoiceAudioPlayer({
    levelMeter: meter,
    createObjectURL: () => 'blob:x',
    revokeObjectURL: () => undefined,
    createAudio: (url) => {
      const el: AudioElementLike = {
        src: url,
        onended: null,
        onerror: null,
        currentTime: 0,
        play: () => Promise.resolve(),
        pause: vi.fn(),
      };
      els.push(el);
      return el;
    },
  });
  return { player, els, start, stop };
}

const blob = () => new Blob(['x'], { type: 'audio/mpeg' });

describe('VoiceAudioPlayer level metering', () => {
  it('starts the meter on play and stops it on end', async () => {
    const { player, els, start, stop } = setup();
    const p = player.playBlob(blob());
    expect(start).toHaveBeenCalledWith(els[0]);
    stop.mockClear();
    els[0]!.onended?.();
    await p;
    expect(stop).toHaveBeenCalled();
  });

  it('stops the meter on error and on stop()', async () => {
    const a = setup();
    const p1 = a.player.playBlob(blob());
    a.stop.mockClear();
    a.els[0]!.onerror?.();
    await p1;
    expect(a.stop).toHaveBeenCalled();

    const b = setup();
    const p2 = b.player.playBlob(blob());
    b.stop.mockClear();
    b.player.stop();
    await p2;
    expect(b.stop).toHaveBeenCalled();
  });

  it('works with metering disabled', async () => {
    const player = new VoiceAudioPlayer({
      levelMeter: null,
      createObjectURL: () => 'blob:x',
      revokeObjectURL: () => undefined,
      createAudio: () => ({
        src: '',
        onended: null,
        onerror: null,
        currentTime: 0,
        play: () => Promise.resolve(),
        pause: () => undefined,
      }),
    });
    const unsub = player.subscribeLevel(() => undefined);
    const p = player.playBlob(blob());
    player.stop();
    expect((await p).stopped).toBe(true);
    unsub();
  });
});
