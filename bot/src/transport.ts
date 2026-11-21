export interface Transport {
  isConnected(): boolean;
  sendText(jid: string, text: string): Promise<void>;
  typing(jid: string, on: boolean): Promise<void>;
  markRead(messageId: string, remoteJid: string): Promise<void>;
}
