import { describe, expect, it, vi } from 'vitest';
import {
  AudioLevelMeter,
  type AudioContextLike,
  type AudioLevelSample,
} from './audioLevelMeter';

function makeHarness(opts: { state?: string; resumeTo?: string; fill?: number } = {}) {
  const frames: Array<() => void> = [];
  const analyser = {
    fftSize: 0,
    frequencyBinCount: 16,
    getByteFrequencyData: vi.fn((arr: Uint8Array) => arr.fill(opts.fill ?? 255)),
    connect: vi.fn(),
    disconnect: vi.fn(),
  };
  const source = { connect: vi.fn(), disconnect: vi.fn() };
  const ctx: AudioContextLike = {
    state: opts.state ?? 'running',
    destination: {},
    resume: vi.fn(async () => {
      ctx.state = opts.resumeTo ?? 'running';
    }),
    createAnalyser: () => analyser,
    createMediaElementSource: vi.fn(() => source),
  };
  const meter = new AudioLevelMeter({
    createContext: () => ctx,
    requestFrame: (cb) => frames.push(cb),
    cancelFrame: vi.fn(),
  });
  const samples: Array<AudioLevelSample | null> = [];
  meter.subscribe((s) => samples.push(s));
  const runFrame = () => frames.shift()?.();
  return { meter, ctx, analyser, source, samples, runFrame, frames };
}

describe('AudioLevelMeter', () => {
  it('publishes smoothed level and bands from the analyser', () => {
    const h = makeHarness();
    h.meter.start({});
    expect(h.analyser.fftSize).toBe(32);
    h.runFrame();
    const first = h.samples[0]!;
    expect(first.level).toBeGreaterThan(0);
    expect(first.level).toBeLessThan(1); // smoothed, not instant
    expect(first.bands).toHaveLength(3);
    for (let i = 0; i < 30; i += 1) h.runFrame();
    const last = h.samples[h.samples.length - 1]!;
    expect(last.level).toBeGreaterThan(0.99);
    expect(last.level).toBeLessThanOrEqual(1);
  });

  it('stops the loop, disconnects the graph and publishes null', () => {
    const h = makeHarness();
    h.meter.start({});
    h.runFrame();
    h.meter.stop();
    expect(h.meter.isRunning()).toBe(false);
    expect(h.source.disconnect).toHaveBeenCalled();
    expect(h.analyser.disconnect).toHaveBeenCalled();
    expect(h.samples[h.samples.length - 1]).toBeNull();
  });

  it('is a safe no-op without AudioContext', () => {
    const meter = new AudioLevelMeter({ createContext: () => null });
    expect(() => {
      meter.start({});
      meter.stop();
    }).not.toThrow();
    expect(meter.isRunning()).toBe(false);
  });

  it('resumes a suspended context before wiring the element', async () => {
    const h = makeHarness({ state: 'suspended' });
    h.meter.start({});
    expect(h.ctx.createMediaElementSource).not.toHaveBeenCalled();
    await Promise.resolve();
    await Promise.resolve();
    expect(h.ctx.createMediaElementSource).toHaveBeenCalledTimes(1);
    expect(h.meter.isRunning()).toBe(true);
  });

  it('never routes the element when the context stays suspended', async () => {
    const h = makeHarness({ state: 'suspended', resumeTo: 'suspended' });
    h.meter.start({});
    await Promise.resolve();
    await Promise.resolve();
    expect(h.ctx.createMediaElementSource).not.toHaveBeenCalled();
    expect(h.meter.isRunning()).toBe(false);
  });

  it('ignores a late resume after stop()', async () => {
    const h = makeHarness({ state: 'suspended' });
    h.meter.start({});
    h.meter.stop();
    await Promise.resolve();
    await Promise.resolve();
    expect(h.ctx.createMediaElementSource).not.toHaveBeenCalled();
  });
});
