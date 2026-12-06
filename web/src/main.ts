import { ApiClient, ApiError, type MeSummary } from './api.ts';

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
  return h('header', {}, h('h1', {}, 'PesaPilot-'), h('p', { class: 'muted' }, 'Your M-Pesa summary, privately.'));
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
    h('p', { class: 'muted' }, 'We keep parsed transaction details only. The raw SMS text is discarded as soon as it is processed.'),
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
  replaceApp(heading(), holder, accountCard(api));
  try {
    holder.replaceChildren(summaryCard(await api.me()));
  } catch (error) {
    holder.replaceChildren(h('p', { class: 'error' }, explain(error)));
  }
}

void main();
