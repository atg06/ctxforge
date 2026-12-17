export class Client {
  get(url: string): string { return url; }
}

export class Cache {
  get(key: string): string { return key; }
  close(): void {}
}
