<?php
namespace App\Models;

use App\Util\Greeter;
use App\Contracts\{Jsonable, Comparable as Cmp};

require_once __DIR__ . '/../helpers.php';

/**
 * A user.
 */
class User implements Jsonable
{
    const ROLE_ADMIN = 'admin';

    public function __construct(private string $first, private string $last)
    {
    }

    /** Full name. */
    public function fullName(): string
    {
        return format_name($this->first, $this->last);
    }

    public static function make(string $first, string $last): static
    {
        return new static($first, $last);
    }

    public function toJson(): string
    {
        return json_encode(['name' => $this->fullName(), 'hi' => Greeter::hello($this->first)]);
    }
}
