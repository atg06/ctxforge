import { greet as hi, Widget } from './lib/widget';
import util from "./lib";
import * as path from 'path';
import type { Opts } from './types';
const fs = require('./lib/legacy');

/** Greets a user. */
export function greet(name: string): string {
  return render(name);
}

// An arrow function
export const arrow = async (a: number, b: { x: number }): Promise<void> => {
  await run(a);
};

export const short = (x: number) => x * 2;

export const LIMIT = 42;

export interface Opts {
  verbose: boolean;
}

export type Id = string | number;

export enum Color { Red, Green }

/**
 * A widget.
 */
export class Widget extends Base {
  constructor(private n: number) {
    super();
  }

  /** Render it. */
  render(ctx: Ctx): string {
    return helper(ctx.name);
  }

  static create(): Widget {
    return new Widget(1);
  }
}

function plain() { return 1 }

namespace Outer {
  export function inside() {}
}
