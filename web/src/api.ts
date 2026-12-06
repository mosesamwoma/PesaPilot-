export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
    this.name = 'ApiError';
  }
}

export interface MeSummary {
  status: string;
  daily_summary: boolean;
  weekly_summary: boolean;
  monthly_summary: boolean;
  transactions: number;
  first_transaction: string | null;
  last_transaction: string | null;
}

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
