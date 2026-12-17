<?php

/**
 * Formats a name.
 */
function format_name(string $first, string $last): string
{
    return trim($first . ' ' . $last);
}

const APP_VERSION = '1.2.0';
