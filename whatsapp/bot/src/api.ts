import type { InboundPayload } from './identity.js';

export interface ImageReply {
  png: Buffer;
  caption: string;
}

export interface InboundResult {
  replies: string[];
  images: ImageReply[];
  clear: boolean;
}

export interface OutboxItem extends InboundResult {
  id: number;
  jid: string;
}

interface RawResult {
  replies?: unknown;
  images?: unknown;
  clear?: unknown;
}

const MAX_PNG_B64 = 2_200_000;

export interface CoreApi {
  inbound(payload: InboundPayload): Promise<InboundResult>;
  claimOutbox(limit: number): Promise<OutboxItem[]>;
  ackOutbox(id: number, delivered: boolean): Promise<void>;
}

function parseResult(result: RawResult): InboundResult {
  const replies = Array.isArray(result.replies)
    ? result.replies.filter((r): r is string => typeof r === 'string' && r.length > 0).slice(0, 5)
    : [];
  const images: ImageReply[] = [];
  if (Array.isArray(result.images)) {
    for (const item of result.images.slice(0, 1)) {
      const entry = item as { png_b64?: unknown; caption?: unknown };
      if (typeof entry?.png_b64 !== 'string' || entry.png_b64.length === 0 || entry.png_b64.length > MAX_PNG_B64) continue;
      const png = Buffer.from(entry.png_b64, 'base64');
      if (png.length < 8 || png[0] !== 0x89 || png[1] !== 0x50 || png[2] !== 0x4e || png[3] !== 0x47) continue;
      images.push({ png, caption: typeof entry.caption === 'string' ? entry.caption.slice(0, 900) : '' });
    }
  }
  return { replies, images, clear: result.clear === true };
}

export class ApiRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = 'ApiRequestError';
  }
}

export class HttpCoreApi implements CoreApi {
  constructor(private readonly baseUrl: string, private readonly token: string,
              private readonly timeoutMs = 90_000) {}

  private async post<T>(path: string, body: unknown): Promise<T> {
    const response = await fetch(this.baseUrl + path, {
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: `Bearer ${this.token}` },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(this.timeoutMs),
      redirect: 'error',
    });
    if (!response.ok) throw new ApiRequestError(response.status, `core API returned ${response.status}`);
    return (await response.json()) as T;
  }

  async inbound(payload: InboundPayload): Promise<InboundResult> {
    return parseResult(await this.post<RawResult>('/internal/inbound', payload));
  }

  async claimOutbox(limit: number): Promise<OutboxItem[]> {
    const result = await this.post<{ items?: unknown }>('/internal/outbox/claim', { limit });
    if (!Array.isArray(result.items)) return [];
    return result.items
      .filter((i): i is RawResult & { id: number; jid: string } => typeof i === 'object' && i !== null &&
        typeof (i as OutboxItem).id === 'number' && typeof (i as OutboxItem).jid === 'string')
      .map((i) => ({ id: i.id, jid: i.jid, ...parseResult(i) }));
  }

  async ackOutbox(id: number, delivered: boolean): Promise<void> {
    await this.post(`/internal/outbox/${id}/ack`, { delivered });
  }
}
