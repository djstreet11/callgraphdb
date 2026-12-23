<?php
if (! function_exists('app')) {
    function app($abstract = null) {}
}
if (! function_exists('resolve')) {
    function resolve($name) {}
}
if (! function_exists('now')) {
    /** @return \Illuminate\Support\Carbon */
    function now($tz = null) {}
}
if (! function_exists('redirect')) {
    /**
     * @return ($to is null ? \Illuminate\Routing\Redirector : \Illuminate\Http\RedirectResponse)
     */
    function redirect($to = null, $status = 302): Redirector|RedirectResponse {}
}
if (! function_exists('session')) {
    /** @return ($key is null ? \Illuminate\Session\SessionManager : ($key is string ? mixed : null)) */
    function session($key = null, $default = null) {}
}
if (! function_exists('auth')) {
    /** @return \Illuminate\Contracts\Auth\Factory|\Illuminate\Contracts\Auth\Guard */
    function auth($guard = null) {}
}
