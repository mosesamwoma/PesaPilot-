import {
  DisconnectReason,
  fetchLatestBaileysVersion,
  makeWASocket,
  normalizeMessageContent,
  useMultiFileAuthState,
} from '@whiskeysockets/baileys';
import type { WAMessage, WASocket } from '@whiskeysockets/baileys';
import { Boom } from '@hapi/boom';
import fs from 'node:fs';
import type { Logger } from 'pino';
import qrcodeTerminal from 'qrcode-terminal';
import type { BotConfig } from './config.js';
import type { MessageLike } from './identity.js';
import type { Transport } from './transport.js';

const RECONNECT_BASE_MS = 5000;
const RECONNECT_MAX_MS = 5 * 60 * 1000;
const FALLBACK_VERSION: [number, number, number] = [2, 3000, 1023223821];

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

export function toWhatsAppText(text: string): string {
  return text.replace(/\*\*([^*\n]+?)\*\*/g, '*$1*');
}

const URL_RE = /\bhttps?:\/\/[^\s<>"']+/gi;

// WhatsApp reliably auto-links a URL when it is the whole message. Sending the
// explanatory text first and the bare URL second avoids "copy the whole thing".
export function splitLinkMessages(text: string): string[] {
  const urls = [...text.matchAll(URL_RE)].map((match) => match[0].replace(/[)\].,;!?]+$/, ''));
  if (urls.length === 0) return [text];
  const withoutUrls = text
    .replace(URL_RE, '')
    .replace(/[^\S\n]+/g, ' ')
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

  constructor(
    private readonly config: BotConfig,
    private readonly baileysLogger: Logger,
    private readonly log: (message: string) => void,
    private readonly onMessage: (message: MessageLike) => void,
  ) {}

  isConnected(): boolean {
    return this.connected && this.sock !== null;
  }

  async start(): Promise<void> {
    fs.mkdirSync(this.config.authPath, { recursive: true, mode: 0o700 });
    const { state, saveCreds } = await useMultiFileAuthState(this.config.authPath);

    let version: [number, number, number];
    try {
      version = (await fetchLatestBaileysVersion()).version;
    } catch {
      this.log('could not fetch latest WhatsApp Web version; using fallback');
      version = FALLBACK_VERSION;
    }

    const sock = makeWASocket({
      auth: state,
      logger: this.baileysLogger,
      version,
      browser: ['Ubuntu', 'Chrome', '120.0.0'],
      syncFullHistory: false,
      markOnlineOnConnect: false,
      generateHighQualityLinkPreview: false,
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
        const status = lastDisconnect?.error instanceof Boom ? lastDisconnect.error.output?.statusCode : undefined;
        if (status === DisconnectReason.loggedOut) {
          this.log('session logged out; clearing credentials and exiting for a fresh pairing');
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
        });
      }
    });
  }

  async sendText(jid: string, text: string): Promise<void> {
    if (!this.sock || !this.connected) throw new Error('not connected');
    for (const part of splitLinkMessages(text)) {
      await this.sock.sendMessage(jid, { text: toWhatsAppText(part) });
    }
  }

  async sendImage(jid: string, png: Buffer, caption: string): Promise<void> {
    if (!this.sock || !this.connected) throw new Error('not connected');
    await this.sock.sendMessage(jid, { image: png, caption: toWhatsAppText(caption) });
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
    if (this.reconnectTimer) clearTimeout(this.reconnectTimer);
    this.sock?.end(undefined);
    this.connected = false;
  }
}
