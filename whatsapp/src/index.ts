import http from 'node:http';
import pino from 'pino';
import { HttpCoreApi } from './api.js';
import { loadConfig } from './config.js';
import { InboundHandler } from './inbound.js';
import { OutboxPump } from './outbox.js';
import { WhatsAppConnection } from './whatsapp.js';

function log(message: string): void {
  console.log(JSON.stringify({ ts: new Date().toISOString(), msg: message }));
}

async function main(): Promise<void> {
  const config = loadConfig();
  const api = new HttpCoreApi(config.apiUrl, config.internalToken);

  let handler: InboundHandler | null = null;
  const connection = new WhatsAppConnection(
    config,
    pino({ level: 'warn' }),
    log,
    (message) => handler?.handle(message),
  );
  handler = new InboundHandler(api, connection, {
    perMinute: config.inboundPerMinute,
    concurrency: config.concurrency,
    maxQueueDepth: config.maxQueueDepth,
    log,
  });
  const pump = new OutboxPump(api, connection, { perMinute: config.outboxPerMinute, log });

  const health = http.createServer((request, response) => {
    const ok = request.url === '/healthz' && connection.isConnected();
    response.writeHead(ok ? 200 : 503, { 'content-type': 'application/json' });
    response.end(JSON.stringify({ connected: connection.isConnected() }));
  });
  health.listen(config.healthPort, '127.0.0.1');

  await connection.start();
  pump.start();
  log('bot started');

  const shutdown = (signal: string): void => {
    log(`received ${signal}, shutting down`);
    pump.stop();
    connection.stop();
    health.close();
    setTimeout(() => process.exit(0), 1500).unref();
  };
  process.on('SIGINT', () => shutdown('SIGINT'));
  process.on('SIGTERM', () => shutdown('SIGTERM'));
  process.on('unhandledRejection', (reason) => log(`unhandled rejection: ${String(reason).slice(0, 200)}`));
  process.on('uncaughtException', (error) => {
    log(`uncaught exception: ${error.message}`);
    shutdown('uncaughtException');
  });
}

main().catch((error: Error) => {
  console.error(`fatal: ${error.message}`);
  process.exit(1);
});
