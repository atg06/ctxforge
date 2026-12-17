export class Base {
  helper(): number { return 2; }
  run(): number { return 1; }
}

export class Dog extends Base {
  speak(): string { return 'woof'; }
  run(): number { return super.run() + 1; }
}

export class Cat {
  speak(): string { return 'meow'; }
  run(): number { return 0; }
}
