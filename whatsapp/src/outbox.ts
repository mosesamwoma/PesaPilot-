import type { CoreApi } from './api.js';
import { jitter, Spacer, sleep } from './limits.js';
import type { Transport } from './transport.js';

export interface PumpOptions {
  perMinute: number;
  batchSize?: number;
  wait?: (ms: number) => Promise<void>;
  random?: () => number;
  now?: () => number;
  log?: (message: string) => void;
}

export class OutboxPump {
  private readonly spacer: Spacer;
  private readonly wait: (ms: number) => Promise<void>;
  private readonly random: () => number;
  private readonly log: (message: string) => void;
  private readonly batchSize: number;
  private running = false;
  private timer: NodeJS.Timeout | null = null;

  constructor(private readonly api: CoreApi, private readonly transport: Transport, options: PumpOptions) {
    this.wait = options.wait ?? sleep;
    this.random = options.random ?? Math.random;
    this.log = options.log ?? (() => undefined);
    this.batchSize = options.batchSize ?? 5;
    this.spacer = new Spacer(Math.ceil(60_000 / options.perMinute), options.now ?? Date.now, this.wait);
  }

  async tick(): Promise<number> {
    if (this.running || !this.transport.isConnected()) return 0;
    this.running = true;
    let sent = 0;
    try {
      const items = await this.api.claimOutbox(this.batchSize);
      for (const item of items) {
        if (item.replies.length === 0 && item.images.length === 0) {
          await this.api.ackOutbox(item.id, true).catch((error: Error) => this.log(`outbox ${item.id} ack failed: ${error.message}`));
          continue;
        }
        await this.spacer.acquire();
        await this.wait(jitter(300, 1800, this.random));
        let delivered = false;
        try {
          await this.typing(item.jid, true);
          for (const reply of item.replies) await this.transport.sendText(item.jid, reply);
          for (const image of item.images) await this.transport.sendImage(item.jid, image.png, image.caption);
          await this.typing(item.jid, false);
          delivered = true;
          sent += 1;
        } catch (error) {
          this.log(`outbox ${item.id} not delivered: ${(error as Error).message}`);
        }
        try {
          await this.api.ackOutbox(item.id, delivered);
        } catch (error) {
          this.log(`outbox ${item.id} ack failed: ${(error as Error).message}`);
        }
      }
    } catch (error) {
      this.log(`outbox claim failed: ${(error as Error).message}`);
    } finally {
      this.running = false;
    }
    return sent;
  }

  private async typing(jid: string, on: boolean): Promise<void> {
    try {
      await this.transport.typing(jid, on);
    } catch {
      this.log('typing indicator failed');
    }
  }

  start(intervalMs = 3000): void {
    this.timer = setInterval(() => void this.tick(), intervalMs);
    this.timer.unref();
  }

  stop(): void {
    if (this.timer) clearInterval(this.timer);
    this.timer = null;
  }
}
