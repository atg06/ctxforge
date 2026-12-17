<?php
namespace App\Util;

trait Loggable
{
    public function log(string $m): void
    {
        echo $m;
    }
}

interface Greets
{
    public function greet(): string;
}

enum Tone: string
{
    case Warm = 'warm';

    public function label(): string
    {
        return ucfirst($this->value);
    }
}

final class Greeter
{
    use Loggable;

    public static function hello(string $name): string
    {
        return 'Hello ' . $name;
    }
}
