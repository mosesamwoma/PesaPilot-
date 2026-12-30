export const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms));

export class SlidingWindow {
  private readonly events = new Map<string, number[]>();

  constructor(
    private readonly maxEvents: number,
    private readonly windowMs: number,
    private readonly maxKeys = 10_000,
    private readonly now: () => number = Date.now,
  ) {}

  hit(key: string): boolean {
    const current = this.now();
    if (this.events.size >= this.maxKeys && !this.events.has(key)) {
      this.evict(current);
      while (this.events.size >= this.maxKeys) {
        const oldest = this.events.keys().next().value;
        if (oldest === undefined) break;
        this.events.delete(oldest);
      }
    }
    const recent = (this.events.get(key) ?? []).filter((t) => current - t < this.windowMs);
    this.events.delete(key);
    if (recent.length >= this.maxEvents) {
      this.events.set(key, recent);
      return false;
    }
    recent.push(current);
    this.events.set(key, recent);
    return true;
  }

  private evict(current: number): void {
    for (const [key, times] of this.events) {
      const last = times[times.length - 1];
      if (last === undefined || current - last >= this.windowMs) this.events.delete(key);
    }
  }
}

export class Semaphore {
  private active = 0;
  private readonly waiters: Array<() => void> = [];

  constructor(private readonly limit: number) {}

  async run<T>(task: () => Promise<T>): Promise<T> {
    if (this.active >= this.limit) {
      await new Promise<void>((resolve) => this.waiters.push(resolve));
    } else {
      this.active += 1;
    }
    try {
      return await task();
    } finally {
      const next = this.waiters.shift();
      if (next === undefined) {
        this.active -= 1;
      } else {
        next();
      }
    }
  }
}

export class KeyedQueue {
  private readonly tails = new Map<string, Promise<void>>();
  private readonly depth = new Map<string, number>();

  constructor(private readonly maxDepth: number) {}

  enqueue(key: string, task: () => Promise<void>): boolean {
    const pending = this.depth.get(key) ?? 0;
    if (pending >= this.maxDepth) return false;
    this.depth.set(key, pending + 1);
    const previous = this.tails.get(key) ?? Promise.resolve();
    const next = previous
      .then(task)
      .catch(() => undefined)
      .finally(() => {
        const left = (this.depth.get(key) ?? 1) - 1;
        if (left <= 0) {
          this.depth.delete(key);
          this.tails.delete(key);
        } else {
          this.depth.set(key, left);
        }
      });
    this.tails.set(key, next);
    return true;
  }

  async idle(): Promise<void> {
    while (this.tails.size > 0) {
      await Promise.all([...this.tails.values()]);
    }
  }
}

export class Spacer {
  private nextAllowed = 0;

  constructor(private readonly intervalMs: number, private readonly now: () => number = Date.now,
              private readonly wait: (ms: number) => Promise<void> = sleep) {}

  async acquire(): Promise<void> {
    const current = this.now();
    const start = Math.max(current, this.nextAllowed);
    this.nextAllowed = start + this.intervalMs;
    if (start > current) await this.wait(start - current);
  }
}

export function jitter(minMs: number, maxMs: number, random: () => number = Math.random): number {
  return Math.floor(minMs + random() * (maxMs - minMs));
}
