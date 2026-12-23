<?php
if (!function_exists('money')) {
    /** Formats an amount. */
    function money($amount) { return number_format($amount, 2); }
}
if (!function_exists('mb_str_pad')) {
    function mb_str_pad($s, $n) { return str_pad($s, $n); }
}
function log_event($name, $payload) {
    Application::db()->query('INSERT INTO log VALUES (?, ?)', array($name, json_encode($payload)));
}
