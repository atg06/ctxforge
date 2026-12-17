import * as util from './util';
import { slugify as slug } from './util';
import { Client, Cache } from './client';
import { Dog } from './models';
import * as path from 'path';

export class Service extends Dog {
  private cache: Cache;

  constructor(private client: Client) {
    super();
    this.cache = new Cache();
  }

  go(): void {
    this.speak();
    this.helper();
    super.run();
    this.client.get('u');
    this.cache.close();
    util.slugify('x');
    slug('y');
    path.join('a', 'b');
    console.log('x');
  }
}

export function build(c: Client) {
  const d = new Dog();
  d.speak();
  c.get('u');
  const k: Cache = make();
  k.get('k');
  return d;
}
