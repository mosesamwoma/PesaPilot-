import type { InboundPayload } from './identity.js';

export interface OutboxItem {
  id: number;
  jid: string;
  body: string;
}

export interface CoreApi {
  inbound(payload: InboundPayload): Promise<string[]>;
  claimOutbox(limit: number): Promise<OutboxItem[]>;
  ackOutbox(id: number, delivered: boolean): Promise<void>;
}

export class ApiRequestError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = 'ApiRequestError';
  }
}

export class HttpCoreApi implements CoreApi {
  constructor(private readonly baseUrl: string, private readonly token: string,
              private readonly timeoutMs = 20_000) {}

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

  async inbound(payload: InboundPayload): Promise<string[]> {
    const result = await this.post<{ replies?: unknown }>('/internal/inbound', payload);
    if (!Array.isArray(result.replies)) return [];
    return result.replies.filter((r): r is string => typeof r === 'string' && r.length > 0).slice(0, 5);
  }

  async claimOutbox(limit: number): Promise<OutboxItem[]> {
    const result = await this.post<{ items?: unknown }>('/internal/outbox/claim', { limit });
    if (!Array.isArray(result.items)) return [];
    return result.items.filter(
      (i): i is OutboxItem => typeof i === 'object' && i !== null &&
        typeof (i as OutboxItem).id === 'number' && typeof (i as OutboxItem).jid === 'string' &&
        typeof (i as OutboxItem).body === 'string',
    );
  }

  async ackOutbox(id: number, delivered: boolean): Promise<void> {
    await this.post(`/internal/outbox/${id}/ack`, { delivered });
  }
}
