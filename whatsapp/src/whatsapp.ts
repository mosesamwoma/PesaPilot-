import {
  DisconnectReason,
  downloadMediaMessage,
  fetchLatestWaWebVersion,
  makeWASocket,
  normalizeMessageContent,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import type { WAMessage, WASocket } from '@whiskeysockets/baileys';
import type { Agent } from 'node:https';
import { HttpsProxyAgent } from 'https-proxy-agent';
import { SocksProxyAgent } from 'socks-proxy-agent';
import fs from 'node:fs';
import type { Logger } from 'pino';
import qrcodeTerminal from 'qrcode-terminal';
import type { BotConfig } from './config.js';
import type { MessageLike } from './identity.js';
import { jitter, sleep } from './limits.js';
import { SentLog } from './sentlog.js';
import type { Transport } from './transport.js';

const MAX_VOICE_SECONDS = 60;
const MAX_VOICE_BYTES = 1_000_000;
const RECONNECT_BASE_MS = 5000;
const RECONNECT_MAX_MS = 5 * 60 * 1000;
const FALLBACK_VERSION: [number, number, number] = [2, 3000, 1023223821];
const SENSITIVE_KEY = /\b(pass(word)?|passwd|secret|token|api[_-]?key|key|auth(orization)?|credential(s)?|session|cookie|pin)\b/i;

function redactText(value: string): string {
  return value
    .replace(/(Bearer\s+)\S+/gi, '$1[redacted]')
    .replace(/(\/\/)[^/@\s]+@/g, '$1[redacted]@')
    .replace(/\b((?:token|password|passwd|secret|api[_-]?key|key|auth|pin)=)[^&\s,;]+/gi, '$1[redacted]')
    .slice(0, 1000);
}

function safePayload(value: unknown, depth = 0): string {
  if (depth >= 3) return '[truncated]';
  if (value === null || value === undefined) return String(value);
  if (Array.isArray(value)) {
    return `[${value.slice(0, 10).map((item) => safePayload(item, depth + 1)).join(', ')}]`;
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value as Record<string, unknown>).slice(0, 20);
    return `{${entries
      .map(([name, item]) => `${name}=${SENSITIVE_KEY.test(name) ? '[redacted]' : safePayload(item, depth + 1)}`)
      .join(', ')}}`;
  }
  return typeof value === 'string' ? redactText(value) : String(value);
}

function disconnectReason(error: unknown): string {
  if (error === null || error === undefined) return 'status=unknown message=no error supplied';
  const candidate = error as {
    message?: unknown;
    statusCode?: unknown;
    output?: { statusCode?: unknown; payload?: unknown };
  };
  const status = candidate.output?.statusCode ?? candidate.statusCode;
  const message = typeof candidate.message === 'string' ? candidate.message : String(error);
  const parts = [
    `status=${typeof status === 'number' ? status : 'unknown'}`,
    `message=${redactText(message)}`,
  ];
  if (candidate.output?.payload !== undefined) parts.push(`payload=${safePayload(candidate.output.payload)}`);
  return parts.join(' ');
}

function proxyAgent(proxyUrl: string): Agent {
  const protocol = new URL(proxyUrl).protocol;
  if (protocol === 'socks5:' || protocol === 'socks5h:') return new SocksProxyAgent(proxyUrl);
  return new HttpsProxyAgent(proxyUrl);
}

export function extractText(message: WAMessage): string {
  const content = normalizeMessageContent(message.message);
  if (!content) return '';
  if (content.conversation) return content.conversation;
  if (content.extendedTextMessage?.text) return content.extendedTextMessage.text;
  if (content.buttonsResponseMessage?.selectedButtonId) return content.buttonsResponseMessage.selectedButtonId;
  if (content.listResponseMessage?.singleSelectReply?.selectedRowId) {
    return content.listResponseMessage.singleSelectReply.selectedRowId;
  }
  return '';
}

async function downloadVoice(message: WAMessage): Promise<Buffer | null> {
  const audio = normalizeMessageContent(message.message)?.audioMessage;
  if (!audio || (audio.seconds ?? 0) > MAX_VOICE_SECONDS || Number(audio.fileLength ?? 0) > MAX_VOICE_BYTES) return null;
  try {
    const data = await downloadMediaMessage(message, 'buffer', {});
    return data.length > 0 && data.length <= MAX_VOICE_BYTES ? data : null;
  } catch {
    return null;
  }
}

export function toWhatsAppText(text: string): string {
  return text.replace(/\*\*([^*\n]+?)\*\*/g, '*$1*');
}

const URL_RE = /\bhttps?:\/\/[^\s<>"']+/gi;

export function splitLinkMessages(text: string): string[] {
  const urls = [...text.matchAll(URL_RE)].map((match) => match[0].replace(/[)\].,;!?]+$/, ''));
  if (urls.length === 0) return [text];
  const withoutUrls = text
    .replace(URL_RE, (url) => (/[)\].,;!?]+$/.exec(url)?.[0] ?? '').replace(/[^)\]]/g, ''))
    .replace(/\(\s*\)/g, '')
    .replace(/[^\S\n]+/g, ' ')
    .replace(/ (?=[)\]])/g, '')
    .replace(/[ \t]+$/gm, '')
    .trim();
  return withoutUrls.length > 0 ? [withoutUrls, ...urls] : urls;
}

export class WhatsAppConnection implements Transport {
  private sock: WASocket | null = null;
  private connected = false;
  private stopping = false;
  private attempts = 0;
  private generation = 0;
  private reconnectTimer: NodeJS.Timeout | null = null;
  private readonly sent: SentLog;

  constructor(
    private readonly config: BotConfig,
    private readonly baileysLogger: Logger,
    private readonly log: (message: string) => void,
    private readonly onMessage: (message: MessageLike) => void,
  ) {
    this.sent = new SentLog(`${config.authPath}/sent-log.json`, log);
  }

  isConnected(): boolean {
    return this.connected && this.sock !== null;
  }

  async start(): Promise<void> {
    fs.mkdirSync(this.config.authPath, { recursive: true, mode: 0o700 });
    const { state, saveCreds } = await useMultiFileAuthState(this.config.authPath);

    let version: [number, number, number] = FALLBACK_VERSION;
    const latest = await fetchLatestWaWebVersion({ signal: AbortSignal.timeout(10_000) });
    if (latest.isLatest) {
      version = latest.version;
      this.log(`WhatsApp Web version ${version.join('.')} fetched live from web.whatsapp.com`);
    } else {
      const detail = latest.error instanceof Error
        ? latest.error.message
        : typeof latest.error === 'string'
          ? latest.error
          : 'unknown error';
      this.log(`live WhatsApp Web version fetch failed (${redactText(detail)}); using fallback ${FALLBACK_VERSION.join('.')}`);
    }

    const agent = this.config.proxyUrl === null ? undefined : proxyAgent(this.config.proxyUrl);
    if (this.config.proxyUrl !== null) {
      this.log(`outbound proxy enabled (${new URL(this.config.proxyUrl).protocol.replace(':', '')}) for WhatsApp`);
    }

    const sock = makeWASocket({
      auth: state,
      logger: this.baileysLogger,
      version,
      browser: ['Ubuntu', 'Chrome', '120.0.0'],
      syncFullHistory: false,
      markOnlineOnConnect: false,
      generateHighQualityLinkPreview: false,
      ...(agent === undefined ? {} : { agent, fetchAgent: agent }),
    });
    const previous = this.sock;
    this.generation += 1;
    const generation = this.generation;
    this.sock = sock;
    if (previous !== null) {
      try {
        previous.ev.removeAllListeners('connection.update');
        previous.ev.removeAllListeners('messages.upsert');
        previous.ev.removeAllListeners('creds.update');
        previous.end(undefined);
      } catch {
        this.log('could not clean up the previous socket');
      }
    }
    sock.ev.on('creds.update', () => {
      if (generation === this.generation) void saveCreds();
    });

    let pairingRequested = false;
    sock.ev.on('connection.update', async (update) => {
      if (generation !== this.generation) return;
      const { connection, lastDisconnect, qr } = update;

      if (qr && this.config.pairingNumber && !pairingRequested && !state.creds.registered) {
        pairingRequested = true;
        try {
          const code = await sock.requestPairingCode(this.config.pairingNumber);
          console.log(`\nPairing code: ${code}\nWhatsApp > Linked devices > Link with phone number\n`);
        } catch (error) {
          pairingRequested = false;
          this.log(`pairing code request failed: ${(error as Error).message}`);
        }
      } else if (qr && !this.config.pairingNumber) {
        console.log('\nScan this QR code: WhatsApp > Linked devices > Link a device\n');
        qrcodeTerminal.generate(qr, { small: true });
      }

      if (connection === 'open') {
        this.connected = true;
        this.attempts = 0;
        this.log('whatsapp connection open');
      }

      if (connection === 'close') {
        this.connected = false;
        const error = lastDisconnect?.error;
        const status = (error as { output?: { statusCode?: number } } | undefined)?.output?.statusCode;
        this.log(`whatsapp close: ${disconnectReason(error)}`);
        if (status === DisconnectReason.loggedOut) {
          this.log('session logged out; clearing credentials and exiting for a fresh pairing');
          this.sent.reset();
          for (const entry of fs.readdirSync(this.config.authPath)) {
            fs.rmSync(`${this.config.authPath}/${entry}`, { recursive: true, force: true });
          }
          process.exit(1);
        }
        if (this.stopping) return;
        const delay = Math.min(RECONNECT_BASE_MS * 2 ** this.attempts, RECONNECT_MAX_MS);
        this.attempts += 1;
        this.log(`disconnected (status ${status ?? 'unknown'}); reconnecting in ${Math.round(delay / 1000)}s`);
        if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
        this.reconnectTimer = setTimeout(() => {
          this.start().catch((error) => {
            this.log(`reconnect failed: ${(error as Error).message}`);
            process.exit(1);
          });
        }, delay);
      }
    });

    sock.ev.on('messages.upsert', async ({ messages, type }) => {
      if (type !== 'notify' || generation !== this.generation) return;
      for (const message of messages) {
        const key = message.key;
        if (!key?.id || !key.remoteJid) continue;
        let alt: string | null = key.remoteJidAlt ?? null;
        if (alt === null && key.remoteJid.endsWith('@lid')) {
          try {
            alt = (await sock.signalRepository.lidMapping.getPNForLID(key.remoteJid)) ?? null;
          } catch {
            alt = null;
          }
        }
        this.onMessage({
          id: key.id,
          remoteJid: key.remoteJid,
          remoteJidAlt: alt,
          fromMe: Boolean(key.fromMe),
          text: extractText(message),
          ...(normalizeMessageContent(message.message)?.audioMessage ? { audio: () => downloadVoice(message) } : {}),
        });
      }
    });
  }

  async sendText(jid: string, text: string): Promise<void> {
    if (!this.sock || !this.connected) throw new Error('not connected');
    for (const part of splitLinkMessages(text)) {
      const sent = await this.sock.sendMessage(jid, { text: toWhatsAppText(part) });
      if (sent?.key.id) this.sent.add(jid, sent.key.id);
    }
  }

  async sendImage(jid: string, png: Buffer, caption: string): Promise<void> {
    if (!this.sock || !this.connected) throw new Error('not connected');
    const sent = await this.sock.sendMessage(jid, { image: png, caption: toWhatsAppText(caption) });
    if (sent?.key.id) this.sent.add(jid, sent.key.id);
  }

  async deleteRecent(jid: string): Promise<void> {
    for (const id of this.sent.recent(jid)) {
      if (!this.sock || !this.connected) throw new Error('not connected');
      await this.sock.sendMessage(jid, { delete: { remoteJid: jid, fromMe: true, id } });
      this.sent.remove(jid, id);
      await sleep(jitter(80, 200, Math.random));
    }
  }

  async typing(jid: string, on: boolean): Promise<void> {
    if (!this.sock || !this.connected) return;
    await this.sock.sendPresenceUpdate(on ? 'composing' : 'paused', jid);
  }

  async markRead(messageId: string, remoteJid: string): Promise<void> {
    if (!this.sock || !this.connected) return;
    await this.sock.readMessages([{ remoteJid, id: messageId, fromMe: false }]);
  }

  stop(): void {
    this.stopping = true;
    this.sent.flush();
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.sock?.end(undefined);
    this.connected = false;
  }
}
