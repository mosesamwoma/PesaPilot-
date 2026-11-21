declare module 'qrcode-terminal' {
  const qrcodeTerminal: {
    generate(text: string, options?: { small?: boolean }, callback?: (code: string) => void): void;
  };
  export default qrcodeTerminal;
}
