import { ApiClient, ApiError, type ImportStatus, type MeSummary } from './api.ts';
import { BatchBuilder, SmsScanner } from './smsScanner.ts';

const MAX_FILE_BYTES = 2 * 1024 * 1024 * 1024;
const POLL_MS = 1500;
const POLL_LIMIT_MS = 10 * 60 * 1000;

type Child = Node | string;

function h(tag: string, attrs: Record<string, string> = {}, ...children: Child[]): HTMLElement {
  const element = document.createElement(tag);
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  for (const child of children) element.append(child);
  return element;
}

function replaceApp(...nodes: Node[]): HTMLElement {
  const app = document.getElementById('app');
  if (app === null) throw new Error('missing #app');
  app.replaceChildren(...nodes);
  return app;
}

function heading(): HTMLElement {
  return h('header', {}, h('h1', {}, 'PesaPilot-'), h('p', { class: 'muted' }, 'Import your M-Pesa history privately.'));
}

function message(title: string, text: string, isError = false): void {
  replaceApp(heading(), h('section', { class: 'card' }, h('h2', { class: isError ? 'error' : '' }, title), h('p', {}, text)));
}

function takeToken(): string | null {
  const match = /^#t=([A-Za-z0-9_-]{20,200})$/.exec(window.location.hash);
  window.history.replaceState(null, '', window.location.pathname);
  return match?.[1] ?? null;
}

function explain(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return 'Your session expired. Send "dashboard" to the bot to get a fresh link.';
    return error.message;
  }
  return 'Something went wrong. Check your connection and try again.';
}

function formatCount(value: number): string {
  return value.toLocaleString('en-KE');
}

function summaryCard(me: MeSummary): HTMLElement {
  const rows: Child[] = [
    h('dt', {}, 'Transactions stored'), h('dd', {}, formatCount(me.transactions)),
  ];
  if (me.first_transaction !== null && me.last_transaction !== null) {
    rows.push(
      h('dt', {}, 'From'), h('dd', {}, new Date(me.first_transaction).toLocaleDateString('en-KE')),
      h('dt', {}, 'To'), h('dd', {}, new Date(me.last_transaction).toLocaleDateString('en-KE')),
    );
  }
  return h('section', { class: 'card' }, h('h2', {}, 'Your data'), h('dl', {}, ...rows));
}

async function pollUntilDone(api: ApiClient, importId: string, onTick: (s: ImportStatus) => void): Promise<ImportStatus> {
  const deadline = Date.now() + POLL_LIMIT_MS;
  for (;;) {
    const status = await api.status(importId);
    onTick(status);
    if (status.status === 'done' || status.status === 'failed') return status;
    if (Date.now() > deadline) throw new ApiError(504, 'Processing is taking longer than expected. Check WhatsApp in a few minutes.');
    await new Promise<void>((resolve) => setTimeout(resolve, POLL_MS));
  }
}

async function runImport(api: ApiClient, file: File, status: HTMLElement, bar: HTMLProgressElement): Promise<ImportStatus> {
  if (file.size > MAX_FILE_BYTES) throw new ApiError(413, 'That file is too large.');
  const start = await api.createImport();
  const scanner = new SmsScanner();
  let seq = 0;
  let sent = 0;
  let readBytes = 0;

  const builder = new BatchBuilder(
    { maxMessages: Math.min(start.max_batch_messages, 500), maxBytes: Math.max(10_000, start.max_batch_bytes - 2000) },
    async (batch) => {
      if (sent + batch.length > start.max_import_messages) throw new ApiError(413, 'That file has too many messages.');
      await api.sendBatch(start.import_id, seq, batch);
      seq += 1;
      sent += batch.length;
    },
  );

  const update = () => {
    bar.value = file.size === 0 ? 0 : Math.min(1, readBytes / file.size);
    status.textContent = `Reading your file… ${formatCount(scanner.stats.scanned)} messages scanned, ` +
      `${formatCount(scanner.stats.kept)} M-Pesa messages found, ${formatCount(sent)} uploaded.`;
  };

  const reader = file.stream().getReader();
  const decoder = new TextDecoder('utf-8');
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    readBytes += value.byteLength;
    await builder.add(scanner.feed(decoder.decode(value, { stream: true })));
    update();
  }
  await builder.add(scanner.feed(decoder.decode()));
  await builder.add(scanner.finish());
  await builder.finish();
  readBytes = file.size;
  update();

  if (sent === 0) {
    await api.complete(start.import_id);
    throw new ApiError(422, 'No M-Pesa messages were found. Use an "SMS Backup & Restore" XML export that includes your M-Pesa inbox.');
  }

  await api.complete(start.import_id);
  status.textContent = 'Processing on the server…';
  return pollUntilDone(api, start.import_id, (s) => {
    status.textContent = `Processing… ${s.batches_done} of ${s.batches_received} parts done.`;
  });
}

function importCard(api: ApiClient, refresh: () => Promise<void>): HTMLElement {
  const input = h('input', { type: 'file', accept: '.xml,text/xml,application/xml' }) as HTMLInputElement;
  const drop = h('label', { class: 'drop' }, h('strong', {}, 'Choose your SMS backup (.xml)'),
    h('p', { class: 'muted' }, 'Your phone reads the file here. Only M-Pesa messages are uploaded; everything else stays on your device.'), input);
  const bar = h('progress', { max: '1', value: '0' }) as HTMLProgressElement;
  const status = h('p', { class: 'muted', role: 'status' });
  const result = h('div');
  const card = h('section', { class: 'card' }, h('h2', {}, 'Import M-Pesa history'), drop, bar, status, result);
  bar.hidden = true;

  const handle = async (file: File | undefined) => {
    if (file === undefined) return;
    input.disabled = true;
    bar.hidden = false;
    result.replaceChildren();
    try {
      const outcome = await runImport(api, file, status, bar);
      status.textContent = '';
      bar.hidden = true;
      const ok = outcome.status === 'done';
      if (ok) drop.hidden = true;
      result.replaceChildren(
        h('p', { class: ok ? 'ok' : 'error' }, ok ? 'Import finished.' : 'Import failed.'),
        h('dl', {}, h('dt', {}, 'New transactions'), h('dd', {}, formatCount(outcome.inserted)),
          h('dt', {}, 'Already stored'), h('dd', {}, formatCount(outcome.duplicates)),
          h('dt', {}, 'Skipped messages'), h('dd', {}, formatCount(outcome.rejected))),
        h('p', {}, ok
          ? 'Uploads are now closed. Go back to WhatsApp and send "today". To add new transactions later, send your PIN, a dash and the M-Pesa message.'
          : 'Nothing was locked. Send "upload" on WhatsApp for a fresh link and try again.'),
      );
      await refresh();
    } catch (error) {
      bar.hidden = true;
      status.textContent = '';
      result.replaceChildren(h('p', { class: 'error' }, explain(error)));
    } finally {
      input.disabled = false;
      input.value = '';
    }
  };

  input.addEventListener('change', () => void handle(input.files?.[0]));
  drop.addEventListener('dragover', (event) => { event.preventDefault(); drop.classList.add('over'); });
  drop.addEventListener('dragleave', () => drop.classList.remove('over'));
  drop.addEventListener('drop', (event) => {
    event.preventDefault();
    drop.classList.remove('over');
    void handle(event.dataTransfer?.files?.[0]);
  });
  return card;
}

function sealedCard(): HTMLElement {
  return h('section', { class: 'card' }, h('h2', {}, 'History already stored'),
    h('p', {}, 'Your SMS backup is stored and uploads are closed. To add a new transaction, send your PIN, a dash and the M-Pesa message on WhatsApp, for example 1234-UFMD8OKA9Z Confirmed. Then delete that message from the chat.'));
}

function accountCard(api: ApiClient): HTMLElement {
  const notice = h('p', { class: 'muted', role: 'status' });
  const download = h('button', { class: 'secondary', type: 'button' }, 'Download my data');
  const confirm = h('input', { type: 'text', placeholder: 'Type DELETE to enable', autocomplete: 'off', 'aria-label': 'Type DELETE to confirm' }) as HTMLInputElement;
  const erase = h('button', { class: 'danger', type: 'button' }, 'Delete everything') as HTMLButtonElement;
  erase.disabled = true;

  confirm.addEventListener('input', () => { erase.disabled = confirm.value !== 'DELETE'; });

  download.addEventListener('click', async () => {
    try {
      const blob = await api.exportData();
      const url = URL.createObjectURL(blob);
      const link = h('a', { href: url, download: 'pesapilot-export.json' });
      document.body.append(link);
      (link as HTMLAnchorElement).click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
    } catch (error) {
      notice.textContent = explain(error);
    }
  });

  erase.addEventListener('click', async () => {
    erase.disabled = true;
    try {
      await api.deleteAccount();
      message('All your data was erased', 'Your transactions, budgets and account have been deleted. You can close this page.');
    } catch (error) {
      notice.textContent = explain(error);
      erase.disabled = confirm.value !== 'DELETE';
    }
  });

  return h('section', { class: 'card' }, h('h2', {}, 'Your data, your control'),
    h('p', { class: 'muted' }, 'We keep parsed transaction details only. The raw SMS text is discarded once your upload is processed.'),
    download, h('p', {}), confirm, erase, notice);
}

async function main(): Promise<void> {
  const token = takeToken();
  if (token === null) {
    message('Open the link from WhatsApp', 'Send "dashboard" to the PesaPilot- bot to get a private, single-use link.', true);
    return;
  }
  const api = new ApiClient();
  try {
    await api.exchange(token);
  } catch (error) {
    message('This link no longer works', explain(error), true);
    return;
  }

  const holder = h('div');
  const importHolder = h('div');
  let rendered = false;
  const refresh = async () => {
    try {
      const me = await api.me();
      holder.replaceChildren(summaryCard(me));
      if (!rendered) {
        rendered = true;
        importHolder.replaceChildren(me.import_sealed ? sealedCard() : importCard(api, refresh));
      }
    } catch (error) {
      holder.replaceChildren(h('p', { class: 'error' }, explain(error)));
    }
  };
  replaceApp(heading(), holder, importHolder, accountCard(api));
  await refresh();
}

void main();
