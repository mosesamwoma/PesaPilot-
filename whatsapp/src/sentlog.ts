import fs from 'node:fs';

const KEEP_MS = 48 * 60 * 60 * 1000;
const KEEP_PER_CHAT = 300;

type Entry = [id: string, at: number];

export class SentLog {
  private chats = new Map<string, Entry[]>();
  private timer: NodeJS.Timeout | null = null;

  constructor(private readonly path: string, private readonly log: (message: string) => void) {
    try {
      this.chats = new Map(Object.entries(JSON.parse(fs.readFileSync(path, 'utf8')) as Record<string, Entry[]>));
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') this.log('sent log was unreadable; starting a new one');
    }
  }

  add(jid: string, id: string): void {
    const recent = this.fresh(jid);
    recent.push([id, Date.now()]);
    this.chats.set(jid, recent.slice(-KEEP_PER_CHAT));
    this.schedule();
  }

  recent(jid: string): string[] {
    return this.fresh(jid).map(([id]) => id).reverse();
  }

  remove(jid: string, id: string): void {
    this.chats.set(jid, this.fresh(jid).filter(([sent]) => sent !== id));
    this.schedule();
  }

  reset(): void {
    this.chats.clear();
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
  }

  flush(): void {
    if (this.timer) clearTimeout(this.timer);
    this.timer = null;
    for (const jid of [...this.chats.keys()]) {
      const recent = this.fresh(jid);
      if (recent.length > 0) this.chats.set(jid, recent);
      else this.chats.delete(jid);
    }
    try {
      fs.writeFileSync(`${this.path}.tmp`, JSON.stringify(Object.fromEntries(this.chats)), { mode: 0o600 });
      fs.renameSync(`${this.path}.tmp`, this.path);
    } catch (error) {
      this.log(`could not save the sent log: ${(error as Error).message}`);
    }
  }

  private fresh(jid: string): Entry[] {
    const cutoff = Date.now() - KEEP_MS;
    return (this.chats.get(jid) ?? []).filter(([, at]) => at > cutoff);
  }

  private schedule(): void {
    if (this.timer) return;
    this.timer = setTimeout(() => this.flush(), 1000);
    this.timer.unref();
  }
}
