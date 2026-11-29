export interface SmsRecord {
  t: number;
  b: string;
}

export interface ScanStats {
  scanned: number;
  kept: number;
  skipped: number;
}

const MPESA_ADDRESSES = new Set(['mpesa', 'mpesajumbe']);
const MIN_BODY = 10;
const MAX_BODY = 1000;
const MAX_TAG_CHARS = 262_144;
const TAG_START = /<sms[\s/>]/g;
const ATTRIBUTE = /([A-Za-z_:][-A-Za-z0-9_:.]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
const ENTITY = /&(#x[0-9a-fA-F]{1,6}|#[0-9]{1,7}|amp|lt|gt|quot|apos);/g;

export function unescapeXml(value: string): string {
  return value.replace(ENTITY, (_match, entity: string) => {
    switch (entity) {
      case 'amp': return '&';
      case 'lt': return '<';
      case 'gt': return '>';
      case 'quot': return '"';
      case 'apos': return "'";
      default: {
        const code = entity.startsWith('#x') ? parseInt(entity.slice(2), 16) : parseInt(entity.slice(1), 10);
        if (!Number.isFinite(code) || code < 0 || code > 0x10ffff || (code >= 0xd800 && code <= 0xdfff)) return ' ';
        if ((code < 32 && code !== 9 && code !== 10 && code !== 13) || (code >= 127 && code <= 159)) return ' ';
        return String.fromCodePoint(code);
      }
    }
  });
}

export function parseAttributes(tag: string): Record<string, string> {
  const result: Record<string, string> = {};
  ATTRIBUTE.lastIndex = 0;
  let match: RegExpExecArray | null;
  while ((match = ATTRIBUTE.exec(tag)) !== null) {
    const name = match[1];
    if (name === undefined) continue;
    result[name] = unescapeXml(match[2] ?? match[3] ?? '');
  }
  return result;
}

export function toRecord(attributes: Record<string, string>): SmsRecord | null {
  const address = (attributes['address'] ?? '').trim().toLowerCase().replace(/[^a-z]/g, '');
  if (!MPESA_ADDRESSES.has(address)) return null;
  if (attributes['type'] !== '1') return null;
  const date = attributes['date'] ?? '';
  if (!/^\d{9,14}$/.test(date)) return null;
  const body = (attributes['body'] ?? '').trim();
  if (body.length < MIN_BODY || body.length > MAX_BODY) return null;
  return { t: Number(date), b: body };
}

export class SmsScanner {
  private buffer = '';
  readonly stats: ScanStats = { scanned: 0, kept: 0, skipped: 0 };

  feed(chunk: string): SmsRecord[] {
    this.buffer += chunk;
    return this.drain(false);
  }

  finish(): SmsRecord[] {
    const rest = this.drain(true);
    this.buffer = '';
    return rest;
  }

  private drain(final: boolean): SmsRecord[] {
    const records: SmsRecord[] = [];
    let position = 0;
    const buffer = this.buffer;

    for (;;) {
      TAG_START.lastIndex = position;
      const start = TAG_START.exec(buffer);
      if (start === null) {
        position = final ? buffer.length : Math.max(position, buffer.length - 5);
        break;
      }
      const end = this.findTagEnd(buffer, start.index);
      if (end === -1) {
        if (buffer.length - start.index > MAX_TAG_CHARS) {
          this.stats.scanned += 1;
          this.stats.skipped += 1;
          position = start.index + 4;
          continue;
        }
        position = final ? buffer.length : start.index;
        break;
      }
      const tag = buffer.slice(start.index, end + 1);
      position = end + 1;
      this.stats.scanned += 1;
      const record = toRecord(parseAttributes(tag));
      if (record === null) {
        this.stats.skipped += 1;
      } else {
        this.stats.kept += 1;
        records.push(record);
      }
    }

    this.buffer = buffer.slice(position);
    return records;
  }

  private findTagEnd(buffer: string, from: number): number {
    let quote = '';
    const limit = Math.min(buffer.length, from + MAX_TAG_CHARS + 1);
    for (let i = from + 4; i < limit; i++) {
      const ch = buffer[i];
      if (quote !== '') {
        if (ch === quote) quote = '';
      } else if (ch === '"' || ch === "'") {
        quote = ch;
      } else if (ch === '>') {
        return i;
      }
    }
    return -1;
  }
}

export interface BatchLimits {
  maxMessages: number;
  maxBytes: number;
}

const encoder = new TextEncoder();

export class BatchBuilder {
  private current: SmsRecord[] = [];
  private bytes = 2;

  constructor(private readonly limits: BatchLimits, private readonly flush: (batch: SmsRecord[]) => Promise<void>) {}

  async add(records: SmsRecord[]): Promise<void> {
    for (const record of records) {
      const size = encoder.encode(JSON.stringify(record)).length + 1;
      if (this.current.length > 0 &&
          (this.current.length >= this.limits.maxMessages || this.bytes + size > this.limits.maxBytes)) {
        await this.emit();
      }
      this.current.push(record);
      this.bytes += size;
    }
  }

  async finish(): Promise<void> {
    if (this.current.length > 0) await this.emit();
  }

  private async emit(): Promise<void> {
    const batch = this.current;
    this.current = [];
    this.bytes = 2;
    await this.flush(batch);
  }
}
