export interface Transport {
  isConnected(): boolean;
  sendText(jid: string, text: string): Promise<void>;
  sendImage(jid: string, png: Buffer, caption: string): Promise<void>;
  typing(jid: string, on: boolean): Promise<void>;
  deleteRecent(jid: string): Promise<void>;
  markRead(messageId: string, remoteJid: string): Promise<void>;
}
