// Minimal React hook harness for node-environment tests (no jsdom required).
// Use with: vi.mock('react', async () => (await import('./hookTestHarness')).reactMock);

type Slot = {
  value?: unknown;
  deps?: unknown[];
  cleanup?: () => void;
};

let active: HookHarness<unknown, unknown> | null = null;

function depsEqual(a: unknown[] | undefined, b: unknown[] | undefined): boolean {
  if (!a || !b || a.length !== b.length) return false;
  return a.every((value, i) => Object.is(value, b[i]));
}

export class HookHarness<TProps, TResult> {
  public result!: TResult;

  private slots: Slot[] = [];
  private cursor = 0;
  private busy = false;
  private needsRender = false;
  private unmounted = false;
  private effects: Array<() => void> = [];

  constructor(
    private readonly hookFn: (props: TProps) => TResult,
    private readonly props: TProps,
  ) {
    this.render();
  }

  unmount(): void {
    if (this.unmounted) return;
    this.unmounted = true;
    this.slots.forEach((slot) => slot.cleanup?.());
  }

  next(): Slot {
    const index = this.cursor++;
    this.slots[index] ??= {};
    return this.slots[index];
  }

  queueEffect(effect: () => void | (() => void), deps?: unknown[]): void {
    const slot = this.next();
    this.effects.push(() => {
      if (depsEqual(slot.deps, deps)) return;
      slot.cleanup?.();
      slot.deps = deps;
      const cleanup = effect();
      slot.cleanup = typeof cleanup === 'function' ? cleanup : undefined;
    });
  }

  schedule(): void {
    if (this.busy) {
      this.needsRender = true;
      return;
    }
    this.render();
  }

  private render(): void {
    if (this.unmounted) return;
    this.busy = true;
    do {
      this.needsRender = false;
      this.cursor = 0;
      this.effects = [];
      active = this as unknown as HookHarness<unknown, unknown>;
      this.result = this.hookFn(this.props);
      active = null;
      this.effects.forEach((run) => run());
    } while (this.needsRender && !this.unmounted);
    this.busy = false;
  }
}

export const reactMock = {
  useReducer<S, A>(reducer: (state: S, action: A) => S, initialArg: S, init?: (arg: S) => S) {
    const harness = active!;
    const slot = harness.next();
    if (!slot.value) {
      const cell = {
        state: init ? init(initialArg) : initialArg,
        dispatch: (action: A) => {
          cell.state = reducer(cell.state, action);
          harness.schedule();
        },
      };
      slot.value = cell;
    }
    const cell = slot.value as { state: S; dispatch: (action: A) => void };
    return [cell.state, cell.dispatch] as const;
  },
  useRef<T>(initialValue: T) {
    const slot = active!.next();
    slot.value ??= { current: initialValue };
    return slot.value as { current: T };
  },
  useCallback<T>(fn: T, deps: unknown[]) {
    const slot = active!.next();
    if (!depsEqual(slot.deps, deps)) {
      slot.value = fn;
      slot.deps = deps;
    }
    return slot.value as T;
  },
  useEffect(effect: () => void | (() => void), deps?: unknown[]) {
    active!.queueEffect(effect, deps);
  },
};
