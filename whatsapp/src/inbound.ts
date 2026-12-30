import { ApiRequestError, type CoreApi, type ImageReply, type InboundResult } from './api.js';
import { buildInbound, senderKey, type MessageLike } from './identity.js';
import { jitter, KeyedQueue, Semaphore, SlidingWindow, sleep } from './limits.js';
import type { Transport } from './transport.js';

export interface InboundOptions {
  perMinute: number;
  concurrency: number;
  maxQueueDepth: number;
  wait?: (ms: number) => Promise<void>;
  random?: () => number;
  log?: (message: string) => void;
}

export class InboundHandler {
  private readonly limiter: SlidingWindow;
  private readonly queue: KeyedQueue;
  private readonly semaphore: Semaphore;
  private readonly wait: (ms: number) => Promise<void>;
  private readonly random: () => number;
  private readonly log: (message: string) => void;
  dropped = 0;

  constructor(private readonly api: CoreApi, private readonly transport: Transport, options: InboundOptions) {
    this.limiter = new SlidingWindow(options.perMinute, 60_000);
    this.queue = new KeyedQueue(options.maxQueueDepth);
    this.semaphore = new Semaphore(options.concurrency);
    this.wait = options.wait ?? sleep;
    this.random = options.random ?? Math.random;
    this.log = options.log ?? (() => undefined);
  }

  handle(message: MessageLike): void {
    const payload = buildInbound(message);
    if (payload === null) return;
    const key = senderKey(payload);
    if (!this.limiter.hit(key)) {
      this.dropped += 1;
      return;
    }
    const accepted = this.queue.enqueue(key, () =>
      this.semaphore.run(async () => {
        let result: InboundResult;
        try {
          const audio = message.audio === undefined ? null : await message.audio();
          if (audio !== null) payload.audio_b64 = audio.toString('base64');
          if (message.audio !== undefined && audio === null) {
            await this.deliver(payload.reply_jid, message, ['I could not read that voice note. Keep it under a minute, or type your question.'], []);
            return;
          }
          result = await this.api.inbound(payload);
        } catch (error) {
          const status = error instanceof ApiRequestError ? error.status : 0;
          this.log(`inbound call failed (status ${status})`);
          if (status === 429) {
            await this.deliver(payload.reply_jid, message, ['You are sending messages too quickly. Please wait a minute.'], []);
          } else if (status === 0 || status >= 500) {
            await this.deliver(payload.reply_jid, message, ['The service is busy right now. Please try again in a minute.'], []);
          }
          return;
        }
        if (result.clear && !(await this.clear(payload.reply_jid))) {
          result.replies = ['This chat is locked, but I could not delete all my replies. Please send *clear* again.'];
        }
        await this.deliver(payload.reply_jid, message, result.replies, result.images);
      }),
    );
    if (!accepted) this.dropped += 1;
  }

  private async clear(jid: string): Promise<boolean> {
    try {
      await this.transport.deleteRecent(jid);
      return true;
    } catch (error) {
      this.log(`clearing replies failed: ${(error as Error).message}`);
      return false;
    }
  }

  private async deliver(jid: string, message: MessageLike, replies: string[], images: ImageReply[]): Promise<void> {
    if ((replies.length === 0 && images.length === 0) || !this.transport.isConnected()) return;
    try {
      await this.transport.markRead(message.id, message.remoteJid);
    } catch {
      this.log('markRead failed');
    }
    for (const reply of replies) {
      try {
        await this.typing(jid, true);
        await this.wait(jitter(400, 1400, this.random));
        await this.transport.sendText(jid, reply);
        await this.typing(jid, false);
      } catch (error) {
        this.log(`reply failed: ${(error as Error).message}`);
        return;
      }
    }
    for (const image of images) {
      try {
        await this.typing(jid, true);
        await this.wait(jitter(400, 1200, this.random));
        await this.transport.sendImage(jid, image.png, image.caption);
        await this.typing(jid, false);
      } catch (error) {
        this.log(`image reply failed: ${(error as Error).message}`);
        return;
      }
    }
  }

  private async typing(jid: string, on: boolean): Promise<void> {
    try {
      await this.transport.typing(jid, on);
    } catch {
      this.log('typing indicator failed');
    }
  }

  idle(): Promise<void> {
    return this.queue.idle();
  }
}
