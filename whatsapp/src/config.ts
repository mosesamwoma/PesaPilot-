export interface BotConfig {
  apiUrl: string;
  internalToken: string;
  authPath: string;
  logLevel: string;
  pairingNumber: string | null;
  proxyUrl: string | null;
  outboxPerMinute: number;
  inboundPerMinute: number;
  concurrency: number;
  maxQueueDepth: number;
  healthPort: number;
}

function integer(env: NodeJS.ProcessEnv, name: string, fallback: number, low: number, high: number): number {
  const raw = (env[name] ?? '').trim();
  if (raw === '') return fallback;
  const value = Number(raw);
  if (!Number.isInteger(value) || value < low || value > high) {
    throw new Error(`${name} must be an integer between ${low} and ${high}`);
  }
  return value;
}

function proxyUrl(env: NodeJS.ProcessEnv): string | null {
  const raw = (env['BOT_PROXY_URL'] ?? '').trim();
  if (raw === '') return null;
  let parsed: URL;
  try {
    parsed = new URL(raw);
  } catch {
    throw new Error('BOT_PROXY_URL is not a valid URL');
  }
  if (!['http:', 'https:', 'socks5:', 'socks5h:'].includes(parsed.protocol)) {
    throw new Error('BOT_PROXY_URL must use http, https or socks5');
  }
  if (parsed.hostname === '') throw new Error('BOT_PROXY_URL must include a host');
  return raw;
}

function isPrivateHost(host: string): boolean {
  if (host === 'localhost' || host === '127.0.0.1' || host === '[::1]') return true;
  if (!host.includes('.')) return true;
  return /^(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})$/.test(host);
}

export function loadConfig(env: NodeJS.ProcessEnv = process.env): BotConfig {
  const apiUrl = (env['BOT_API_URL'] ?? 'http://core:8000').trim().replace(/\/+$/, '');
  let parsed: URL;
  try {
    parsed = new URL(apiUrl);
  } catch {
    throw new Error('BOT_API_URL is not a valid URL');
  }
  if (parsed.protocol !== 'https:' && !(parsed.protocol === 'http:' && isPrivateHost(parsed.hostname))) {
    throw new Error('BOT_API_URL must be https, or http on a private/internal hostname');
  }

  const internalToken = (env['PP_INTERNAL_TOKEN'] ?? '').trim();
  if (internalToken.length < 32 || new Set(internalToken).size < 12) {
    throw new Error('PP_INTERNAL_TOKEN is missing, shorter than 32 characters, or not random enough');
  }

  const pairing = (env['BOT_PAIRING_NUMBER'] ?? '').trim();
  if (pairing !== '' && !/^\d{8,15}$/.test(pairing)) {
    throw new Error('BOT_PAIRING_NUMBER must be digits only, with country code and no +');
  }

  return {
    apiUrl,
    internalToken,
    authPath: (env['BAILEYS_AUTH_PATH'] ?? '/data/baileys').trim(),
    logLevel: (env['BOT_LOG_LEVEL'] ?? 'info').trim(),
    pairingNumber: pairing === '' ? null : pairing,
    proxyUrl: proxyUrl(env),
    outboxPerMinute: integer(env, 'BOT_OUTBOX_PER_MINUTE', 20, 1, 120),
    inboundPerMinute: integer(env, 'BOT_INBOUND_PER_MINUTE', 10, 1, 120),
    concurrency: integer(env, 'BOT_CONCURRENCY', 6, 1, 32),
    maxQueueDepth: integer(env, 'BOT_MAX_QUEUE_DEPTH', 3, 1, 20),
    healthPort: integer(env, 'BOT_HEALTH_PORT', 9100, 1024, 65535),
  };
}
