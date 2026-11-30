import type { SmsRecord } from './smsScanner.ts';

export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = 'ApiError';
  }
}

export interface ImportStatus {
  import_id: string;
  status: 'open' | 'closed' | 'running' | 'done' | 'failed';
  batches_received: number;
  batches_done: number;
  messages_received: number;
  inserted: number;
  duplicates: number;
  rejected: number;
}

export interface MeSummary {
  status: string;
  weekly_summary: boolean;
  monthly_summary: boolean;
  import_sealed: boolean;
  transactions: number;
  first_transaction: string | null;
  last_transaction: string | null;
}

export interface ImportStart {
  import_id: string;
  max_batch_messages: number;
  max_batch_bytes: number;
  max_import_messages: number;
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

export class ApiClient {
  private session: string | null = null;

  constructor(private readonly base: string = '') {}

  private async request<T>(method: string, path: string, body?: unknown, auth = true): Promise<T> {
    const headers: Record<string, string> = {};
    if (body !== undefined) headers['content-type'] = 'application/json';
    if (auth) {
      if (this.session === null) throw new ApiError(401, 'Not signed in');
      headers['authorization'] = `Bearer ${this.session}`;
    }
    const init: RequestInit = {
      method, headers, credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer', redirect: 'error',
    };
    if (body !== undefined) init.body = JSON.stringify(body);
    const response = await fetch(this.base + path, init);
    if (!response.ok) {
      let detail = 'Request failed';
      try {
        const payload = (await response.json()) as { detail?: unknown };
        if (typeof payload.detail === 'string') detail = payload.detail;
      } catch {
        detail = `Request failed (${response.status})`;
      }
      throw new ApiError(response.status, detail);
    }
    return (await response.json()) as T;
  }

  async exchange(token: string): Promise<void> {
    const result = await this.request<{ session_token: string }>('POST', '/v1/session/exchange', { token }, false);
    this.session = result.session_token;
  }

  me(): Promise<MeSummary> {
    return this.request('GET', '/v1/me');
  }

  createImport(): Promise<ImportStart> {
    return this.request('POST', '/v1/imports');
  }

  async sendBatch(importId: string, seq: number, messages: SmsRecord[]): Promise<void> {
    let attempt = 0;
    for (;;) {
      try {
        await this.request('POST', `/v1/imports/${importId}/batches`, { seq, messages });
        return;
      } catch (error) {
        const retryable = !(error instanceof ApiError) || error.status === 429 || error.status >= 500;
        attempt += 1;
        if (!retryable || attempt >= 5) throw error;
        await sleep(Math.min(500 * 2 ** attempt, 8000));
      }
    }
  }

  complete(importId: string): Promise<ImportStatus> {
    return this.request('POST', `/v1/imports/${importId}/complete`);
  }

  status(importId: string): Promise<ImportStatus> {
    return this.request('GET', `/v1/imports/${importId}`);
  }

  async exportData(): Promise<Blob> {
    if (this.session === null) throw new ApiError(401, 'Not signed in');
    const response = await fetch(this.base + '/v1/me/export', {
      headers: { authorization: `Bearer ${this.session}` },
      credentials: 'omit', cache: 'no-store', referrerPolicy: 'no-referrer',
    });
    if (!response.ok) throw new ApiError(response.status, 'Could not export your data');
    return response.blob();
  }

  async deleteAccount(): Promise<void> {
    await this.request('DELETE', '/v1/me', { confirm: 'DELETE' });
    this.session = null;
  }
}
