export type IdKind = 'pn' | 'lid';

export interface IdentityRef {
  kind: IdKind;
  value: string;
}

export interface ParsedJid {
  kind: IdKind;
  value: string;
  jid: string;
}

const JID = /^(\d{5,20})(?::\d{1,3})?@(s\.whatsapp\.net|lid)$/;

export function parseJid(jid: string | null | undefined): ParsedJid | null {
  if (!jid) return null;
  const match = JID.exec(jid);
  if (!match) return null;
  const digits = match[1] as string;
  const kind: IdKind = match[2] === 'lid' ? 'lid' : 'pn';
  return { kind, value: digits, jid: `${digits}@${match[2]}` };
}

export interface InboundPayload {
  ids: IdentityRef[];
  reply_jid: string;
  message_id: string;
  text: string;
  audio_b64?: string;
}

export interface MessageLike {
  id: string;
  remoteJid: string;
  remoteJidAlt: string | null;
  fromMe: boolean;
  text: string;
  audio?: () => Promise<Buffer | null>;
}

export function isDirectUserChat(remoteJid: string): boolean {
  return parseJid(remoteJid) !== null;
}

export function buildInbound(message: MessageLike): InboundPayload | null {
  if (message.fromMe) return null;
  const primary = parseJid(message.remoteJid);
  if (primary === null) return null;
  const alt = parseJid(message.remoteJidAlt);

  const ids: IdentityRef[] = [{ kind: primary.kind, value: primary.value }];
  if (alt !== null && !(alt.kind === primary.kind && alt.value === primary.value)) {
    ids.push({ kind: alt.kind, value: alt.value });
  }
  const phoneJid = [primary, alt].find((p) => p !== null && p.kind === 'pn');
  const replyJid = phoneJid ? phoneJid.jid : primary.jid;

  const text = message.text.replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/g, ' ').replace(/[\ud800-\udbff](?![\udc00-\udfff])|(?<![\ud800-\udbff])[\udc00-\udfff]/g, ' ').trim().slice(0, 2000);
  if ((text === '' && message.audio === undefined) || !/^[A-Za-z0-9_.:-]{3,120}$/.test(message.id)) return null;
  return { ids, reply_jid: replyJid, message_id: message.id, text };
}

export function senderKey(payload: InboundPayload): string {
  const first = payload.ids[0];
  return first ? `${first.kind}:${first.value}` : 'unknown';
}
